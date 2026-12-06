# -*- coding: utf-8 -*-

import os
from io import BytesIO, StringIO

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NullObject,
    NumberObject,
    TextStringObject,
)

from PyPDFForm import (
    Annotations,
    Fields,
    InvalidInputError,
    PdfArray,
    PdfWrapper,
    RawElements,
)
from PyPDFForm.lib import hooks
from PyPDFForm.lib.constants import FEATURE_HOOKS, PdfVersion
from PyPDFForm.lib.middleware.text import Text
from PyPDFForm.lib.utils import (
    get_catalog_version,
    get_output_version,
    get_required_version,
    get_version,
    set_version,
)
from tests.support.builders import (
    blank_pdf,
    pdf_with_catalog_version,
    text_fields,
    with_catalog_reference,
    with_null_acroform,
    with_parent_cycle,
    with_transparent_centered_field,
    without_default_appearance,
)
from tests.support.checks import assert_error_category


def test_version(pdf_samples):
    versions = ["1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "2.0"]

    for version in versions:
        obj = PdfWrapper(os.path.join(pdf_samples, "versions", f"{version}.pdf"))
        assert obj.version == version
        assert obj.change_version("2.0").version == "2.0"

    obj = PdfWrapper(os.path.join(pdf_samples, "versions", "unknown.pdf"))
    assert obj.version is None
    stream = obj.read()
    assert stream.startswith(b"%PDF-2.1")
    assert get_version(b"not a pdf") is None
    assert set_version(stream, obj.version, None) == stream
    assert set_version(b"not a pdf", None, "2.0") == b"not a pdf"
    assert set_version(b"prefix %PDF-1.7\n", "1.7", "2.0") == b"prefix %PDF-2.0\n"
    assert obj.change_version("2.0").version == "2.0"
    assert obj.read().startswith(b"%PDF-2.0")


@pytest.mark.parametrize("read_version_first", [False, True])
@pytest.mark.parametrize(
    "operation",
    [
        lambda obj: obj.remove_fields(["test"]),
        lambda obj: obj.fill({"test": "test_1"}),
        lambda obj: setattr(obj.widgets["test"], "font_size", 20),
        lambda obj: setattr(obj, "title", "My PDF"),
    ],
    ids=["remove_fields", "fill", "widget_property", "title"],
)
def test_version_kept_after_rewrite(template_stream, operation, read_version_first):
    obj = PdfWrapper(template_stream)
    if read_version_first:
        assert obj.version == "1.7"

    operation(obj)

    assert obj.version == "1.7"
    assert obj.read().startswith(b"%PDF-1.7")
    assert obj.pages[0].version == "1.7"
    assert obj.pages[0].read().startswith(b"%PDF-1.7")


def test_change_version_after_rewrite(template_stream):
    obj = PdfWrapper(template_stream, title="My PDF")
    assert obj.version == "1.7"
    assert obj.read().startswith(b"%PDF-1.7")

    obj.remove_fields(["test"]).change_version("2.0")
    assert obj.version == "2.0"
    assert obj.read().startswith(b"%PDF-2.0")
    assert obj.pages[0].read().startswith(b"%PDF-2.0")

    # the version PDF writers emit by default
    obj.fill({"test_2": "test_2"}).change_version("1.3")
    assert obj.version == "1.3"
    assert obj.read().startswith(b"%PDF-1.3")
    assert obj.pages[0].read().startswith(b"%PDF-1.3")


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ({}, None),
        ({"/FontFile2": NullObject()}, "1.1"),
        ({"/OpenAction": ArrayObject()}, "1.1"),
        ({"/S": NameObject("/URI")}, "1.1"),
        ({"/AcroForm": DictionaryObject()}, "1.2"),
        ({"/Subtype": NameObject("/Widget")}, "1.2"),
        ({"/Filter": NameObject("/FlateDecode")}, "1.2"),
        (
            {
                "/Filter": ArrayObject(
                    [NameObject("/ASCIIHexDecode"), NameObject("/FlateDecode")]
                )
            },
            "1.2",
        ),
        ({"/Filter": NameObject("/ASCIIHexDecode")}, None),
        ({"/ToUnicode": NullObject()}, "1.2"),
        ({"/S": NameObject("/JavaScript")}, "1.3"),
        ({"/FT": NameObject("/Sig")}, "1.3"),
        ({"/FT": NameObject("/Tx")}, None),
        ({"/TU": TextStringObject("tooltip")}, "1.3"),
        ({"/Subtype": NameObject("/Stamp")}, "1.3"),
        ({"/Subtype": NameObject("/Highlight")}, "1.3"),
        ({"/Subtype": NameObject("/Underline")}, "1.3"),
        ({"/Subtype": NameObject("/StrikeOut")}, "1.3"),
        ({"/Subtype": NameObject("/Squiggly")}, "1.4"),
        ({"/Subtype": NameObject("/Text")}, None),
        ({"/T": TextStringObject("Reviewer")}, "1.1"),
        ({"/Subtype": DictionaryObject()}, None),
        ({"/SMask": NameObject("/None")}, "1.4"),
        ({"/CA": FloatObject(0.5)}, "1.4"),
        ({"/ca": NumberObject(1)}, "1.4"),
        # a widget's caption in /MK
        ({"/CA": TextStringObject("4")}, None),
        ({"/Ff": NumberObject(1 << 24)}, "1.5"),
        ({"/Ff": NumberObject(1 << 12)}, None),
        ({"/S": NameObject("/JavaScript"), "/Ff": NumberObject(1 << 24)}, "1.5"),
    ],
)
def test_required_version(entries, expected):
    writer = PdfWriter()
    writer.add_blank_page(width=360, height=360)
    add_object = writer._add_object  # type: ignore # noqa: SLF001
    test_dict = DictionaryObject(
        {NameObject(key): value for key, value in entries.items()}
    )
    reference = add_object(test_dict)
    # an indirect value, and a cycle back to the dictionary
    test_dict[NameObject("/Self")] = reference
    writer.root_object[NameObject("/Test")] = add_object(
        ArrayObject([reference, add_object(DictionaryObject())])
    )
    with BytesIO() as f:
        writer.write(f)
        stream = f.getvalue()

    assert get_required_version(stream) == expected


def test_required_version_of_title_and_unreadable_streams():
    writer = PdfWriter()
    writer.add_blank_page(width=360, height=360)
    writer.root_object[NameObject("/Test")] = DictionaryObject(
        {NameObject("/Title"): TextStringObject("not the document title")}
    )
    with BytesIO() as f:
        writer.write(f)
        assert get_required_version(f.getvalue()) is None

    writer.add_metadata({"/Title": "My PDF"})
    with BytesIO() as f:
        writer.write(f)
        assert get_required_version(f.getvalue()) == "1.1"

    assert get_required_version(b"") is None
    assert get_required_version(b"not a pdf") is None


@pytest.mark.parametrize(
    ("version", "baseline", "required", "expected"),
    [
        ("1.7", "1.4", "1.5", "1.7"),
        ("1.1", None, "1.2", "1.2"),
        ("1.1", "1.0", "1.2", "1.2"),
        # the template already understates its own content
        ("1.0", "1.4", "1.2", "1.0"),
        ("1.1", "1.0", None, "1.1"),
        (None, None, "1.2", "1.2"),
        (None, None, None, None),
        ("unknown", None, "1.2", "1.2"),
    ],
)
def test_output_version(version, baseline, required, expected):
    assert get_output_version(version, baseline, required) == expected


@pytest.mark.parametrize(
    ("template_version", "operation", "expected", "expected_page"),
    [
        (
            "1.0",
            lambda obj, font, image: obj.annotate(
                [Annotations.TextAnnotation(1, 10, 10)]
            ),
            "1.0",
            "1.0",
        ),
        (
            "1.0",
            lambda obj, font, image: obj.draw([RawElements.RawText("text", 1, 10, 10)]),
            "1.0",
            "1.0",
        ),
        (
            "1.0",
            lambda obj, font, image: setattr(obj, "title", "My PDF"),
            "1.1",
            "1.1",
        ),
        (
            "1.0",
            lambda obj, font, image: obj.annotate(
                [Annotations.TextAnnotation(1, 10, 10, title="Reviewer")]
            ),
            "1.1",
            "1.1",
        ),
        (
            "1.0",
            lambda obj, font, image: obj.annotate(
                [Annotations.LinkAnnotation(1, 10, 10, uri="https://example.com")]
            ),
            "1.1",
            "1.1",
        ),
        (
            "1.1",
            lambda obj, font, image: obj.bulk_create_fields(
                [Fields.TextField("name", 1, 50, 50, width=100, height=20)]
            ),
            "1.2",
            "1.2",
        ),
        (
            "1.0",
            lambda obj, font, image: obj.register_font("new_font", font),
            "1.2",
            "1.2",
        ),
        (
            "1.2",
            lambda obj, font, image: setattr(
                obj, "on_open_javascript", "app.alert('opened');"
            ),
            "1.3",
            # pages don't copy the document-open action
            "1.2",
        ),
        (
            "1.2",
            lambda obj, font, image: obj.bulk_create_fields(
                [Fields.SignatureField("signature", 1, 50, 50)]
            ),
            "1.3",
            "1.3",
        ),
        (
            "1.2",
            lambda obj, font, image: obj.bulk_create_fields(
                [Fields.TextField("name", 1, 50, 50, tooltip="tooltip")]
            ),
            "1.3",
            "1.3",
        ),
        (
            "1.2",
            lambda obj, font, image: obj.annotate(
                [
                    Annotations.RubberStampAnnotation(1, 10, 10),
                    Annotations.HighlightAnnotation(1, 40, 10),
                    Annotations.UnderlineAnnotation(1, 70, 10),
                    Annotations.StrikeOutAnnotation(1, 100, 10),
                ]
            ),
            "1.3",
            "1.3",
        ),
        (
            "1.3",
            lambda obj, font, image: obj.annotate(
                [Annotations.SquigglyAnnotation(1, 10, 10)]
            ),
            "1.4",
            "1.4",
        ),
        (
            "1.3",
            lambda obj, font, image: obj.draw(
                [RawElements.RawImage(image, 1, 10, 10, 50, 50)]
            ),
            "1.4",
            "1.4",
        ),
        (
            "1.4",
            lambda obj, font, image: obj.bulk_create_fields(
                [Fields.TextField("name", 1, 50, 50, max_length=4, comb=True)]
            ),
            "1.5",
            "1.5",
        ),
        (
            "1.7",
            lambda obj, font, image: obj.bulk_create_fields(
                [Fields.TextField("name", 1, 50, 50, max_length=4, comb=True)]
            ),
            "1.7",
            "1.7",
        ),
    ],
    ids=[
        "text_annotation",
        "draw_text",
        "title",
        "text_annotation_title",
        "uri_link",
        "text_field",
        "register_font",
        "on_open_javascript",
        "signature_field",
        "tooltip",
        "stamp_and_text_markup",
        "squiggly",
        "transparent_image",
        "comb",
        "comb_on_newer_template",
    ],
)
def test_version_raised_for_added_feature(
    sample_font_stream,
    image_samples,
    template_version,
    operation,
    expected,
    expected_page,
):
    obj = PdfWrapper(blank_pdf(template_version))
    operation(
        obj,
        sample_font_stream,
        os.path.join(image_samples, "sample_transparent_png.png"),
    )

    assert obj.version == expected
    assert obj.read().startswith(f"%PDF-{expected}".encode())
    assert obj.pages[0].version == expected_page
    assert obj.pages[0].read().startswith(f"%PDF-{expected_page}".encode())
    assert PdfArray([obj]).merge().pdf.read().startswith(f"%PDF-{expected}".encode())


def test_version_kept_when_template_understates_its_content(pdf_samples):
    # the template declares 1.0 but has an AcroForm and constant opacity (1.4)
    obj = PdfWrapper(os.path.join(pdf_samples, "versions", "1.0.pdf"))
    obj.annotate([Annotations.RubberStampAnnotation(1, 10, 10)])
    assert obj.version == "1.0"
    assert obj.read().startswith(b"%PDF-1.0")
    assert obj.pages[0].read().startswith(b"%PDF-1.0")

    obj.bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50, max_length=4, comb=True)]
    )
    assert obj.version == "1.5"
    assert obj.read().startswith(b"%PDF-1.5")


def test_change_version_kept_for_existing_features():
    obj = PdfWrapper(blank_pdf("1.1")).bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50, width=100, height=20)]
    )
    assert obj.version == "1.2"

    obj.change_version("1.1")
    assert obj.version == "1.1"
    assert obj.read().startswith(b"%PDF-1.1")
    assert obj.pages[0].read().startswith(b"%PDF-1.1")
    assert PdfArray([obj]).merge().pdf.read().startswith(b"%PDF-1.1")

    obj.annotate([Annotations.RubberStampAnnotation(1, 10, 10)])
    assert obj.version == "1.3"
    assert obj.read().startswith(b"%PDF-1.3")
    assert obj.pages[0].read().startswith(b"%PDF-1.3")


@pytest.mark.parametrize("option", ["need_appearances", "generate_appearance_streams"])
def test_change_version_kept_for_output_options(option):
    # without a change, the AcroForm that read() adds for the option raises 1.1
    assert PdfWrapper(blank_pdf("1.1"), **{option: True}).version == "1.2"

    obj = PdfWrapper(blank_pdf("1.7"), **{option: True}).change_version("1.1")
    assert obj.version == "1.1"
    assert obj.read().startswith(b"%PDF-1.1")
    assert obj.pages[0].read().startswith(b"%PDF-1.1")

    obj.annotate([Annotations.RubberStampAnnotation(1, 10, 10)])
    assert obj.version == "1.3"
    assert obj.read().startswith(b"%PDF-1.3")


@pytest.mark.parametrize("version", ["1.7", "1.4"])
def test_version_keeps_pending_widget_changes(template_stream, version):
    stream = without_default_appearance(template_stream, "test")
    obj = PdfWrapper(set_version(stream, get_version(stream), version))
    assert obj.version == version

    obj.widgets["test"].font_size = 20
    assert obj.version == version
    assert obj.widgets["test"].font_size == 20
    assert obj.widgets["test"].hooks_to_trigger

    # the font size can't be set without a default appearance
    with pytest.raises(ValueError, match="Cannot change /DA"):
        obj.read()


@pytest.mark.parametrize(
    ("template_version", "field_options", "changes", "expected"),
    [
        ("1.2", {}, [("tooltip", "tooltip")], "1.3"),
        ("1.2", {}, [("tooltip", "tooltip"), ("tooltip", "")], "1.2"),
        ("1.2", {}, [("on_hovered_over_javascript", "app.alert('over');")], "1.3"),
        ("1.2", {}, [("on_blurred_javascript", "app.alert('blurred');")], "1.3"),
        # an empty script still writes a JavaScript action
        ("1.2", {}, [("on_focused_javascript", "")], "1.3"),
        ("1.4", {}, [("max_length", 4)], "1.4"),
        ("1.4", {}, [("comb", True)], "1.5"),
        ("1.4", {}, [("comb", False)], "1.4"),
        ("1.4", {}, [("comb", True), ("comb", False)], "1.4"),
        # the only comb field, already written, is cleared
        ("1.4", {"comb": True}, [("comb", False)], "1.4"),
        ("1.4", {"comb": True}, [("comb", False), ("comb", True)], "1.5"),
    ],
)
def test_version_previews_pending_widget_changes(
    template_version, field_options, changes, expected
):
    obj = PdfWrapper(blank_pdf(template_version)).bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50, max_length=4, **field_options)]
    )
    obj.read()
    for name, value in changes:
        setattr(obj.widgets["name"], name, value)
    queued = list(obj.widgets["name"].hooks_to_trigger)

    assert obj.version == expected
    assert obj.widgets["name"].hooks_to_trigger == queued

    assert obj.read().startswith(f"%PDF-{expected}".encode())
    assert obj.version == expected


def test_version_keeps_pending_javascript_file():
    obj = PdfWrapper(blank_pdf("1.2")).bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50)]
    )
    obj.widgets["name"].on_focused_javascript = StringIO("app.alert('focused');")
    assert obj.version == "1.3"

    annotation = PdfReader(BytesIO(obj.read())).pages[0]["/Annots"][0].get_object()
    assert annotation["/AA"]["/Fo"]["/JS"] == "app.alert('focused');"


def test_version_leaves_unreadable_javascript_path_to_read(tmp_path):
    path = tmp_path / "invalid.js"
    path.write_bytes(b"app.alert('\xff\xfe');")
    obj = PdfWrapper(blank_pdf("1.2")).bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50)]
    )
    obj.read()

    obj.widgets["name"].on_focused_javascript = str(path)
    # only whether a script is written matters, so the file isn't opened
    assert obj.version == "1.3"
    assert obj.widgets["name"].hooks_to_trigger

    with pytest.raises(UnicodeDecodeError):
        obj.read()


def test_pending_feature_hooks_are_widget_hooks():
    hook_names = set(
        Text("name").SET_ATTR_TRIGGER_HOOK_MAP.values()
    )  # including those of every widget
    for hook in FEATURE_HOOKS:
        assert hook in hook_names
        assert callable(getattr(hooks, hook))


@pytest.mark.parametrize(
    ("catalog_version", "expected"),
    [
        (NameObject("/1.4"), "1.4"),
        (NameObject("/2.0"), "2.0"),
        (NameObject("/3.0"), None),
        (TextStringObject("1.4"), None),
        (NullObject(), None),
    ],
)
def test_catalog_version(catalog_version, expected):
    stream = pdf_with_catalog_version("1.1", catalog_version)
    assert get_catalog_version(stream) == expected


def test_catalog_version_of_unreadable_streams():
    assert get_catalog_version(b"") is None
    assert get_catalog_version(b"not a pdf") is None
    assert get_catalog_version(blank_pdf("1.1")) is None


def test_pages_keep_catalog_version():
    obj = PdfWrapper(
        pdf_with_catalog_version("1.1", NameObject("/1.4"), squiggly_page=2)
    ).bulk_create_fields([Fields.TextField("name", 1, 50, 50)])

    # the catalog override is kept and covers the new form, so the header is too
    output = obj.read()
    assert output.startswith(b"%PDF-1.1")
    assert PdfReader(BytesIO(output)).root_object["/Version"] == "/1.4"
    assert obj.version == "1.1"

    # the page has no catalog, so the override moves to its header
    assert obj.pages[0].version == "1.4"
    assert obj.pages[0].read().startswith(b"%PDF-1.4")
    assert "/Version" not in PdfReader(BytesIO(obj.pages[0].read())).root_object

    # a feature newer than the override still raises both
    obj.bulk_create_fields(
        [Fields.TextField("comb", 1, 50, 100, max_length=4, comb=True)]
    )
    assert obj.read().startswith(b"%PDF-1.5")
    assert obj.pages[0].read().startswith(b"%PDF-1.5")


def test_catalog_version_keeps_header_of_document_without_new_features():
    obj = PdfWrapper(
        pdf_with_catalog_version("1.1", NameObject("/1.4"))
    ).bulk_create_fields([Fields.TextField("name", 1, 50, 50)])
    assert obj.version == "1.1"
    assert obj.read().startswith(b"%PDF-1.1")
    assert obj.pages[0].read().startswith(b"%PDF-1.4")


@pytest.mark.parametrize(
    "versions", [("1.4", "2.0"), ("2.0", "1.4")], ids=["newest-last", "newest-first"]
)
def test_merge_takes_newest_version(versions):
    # the merged PDF has every input's content, so it needs every input's version
    merged = PdfArray([PdfWrapper(blank_pdf(each)) for each in versions]).merge().pdf

    assert merged.version == "2.0"
    assert merged.read().startswith(b"%PDF-2.0")


def test_merge_takes_version_raised_for_added_feature():
    # the comb field raises the first input from 1.1 to 1.5, in its own read()
    # and in the merged PDF
    raised = PdfWrapper(blank_pdf("1.1")).bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50, max_length=4, comb=True)]
    )
    merged = PdfArray([raised, PdfWrapper(blank_pdf("1.4"))]).merge().pdf

    assert merged.read().startswith(b"%PDF-1.5")


def test_merge_keeps_newest_catalog_version():
    # a catalog /Version overrides an older header, so the merged PDF keeps
    # the newest one in its catalog
    merged = (
        PdfArray(
            [
                PdfWrapper(pdf_with_catalog_version("1.1", NameObject("/1.6"))),
                PdfWrapper(pdf_with_catalog_version("1.4", NameObject("/1.5"))),
            ]
        )
        .merge()
        .pdf
    )

    output = merged.read()
    assert output.startswith(b"%PDF-1.4")
    assert get_catalog_version(output) == "1.6"
    # a page has no catalog, so the override moves to its header
    assert merged.pages[0].read().startswith(b"%PDF-1.6")


def test_merge_keeps_version_that_understates_content(pdf_samples):
    # the first input declares 1.0 but has an AcroForm and constant opacity
    # (1.4); its own read() keeps 1.0, and so does the merged PDF
    merged = (
        PdfArray(
            [
                PdfWrapper(os.path.join(pdf_samples, "versions", "1.0.pdf")),
                PdfWrapper(blank_pdf("1.0")),
            ]
        )
        .merge()
        .pdf
    )

    assert merged.read().startswith(b"%PDF-1.0")


@pytest.mark.parametrize(
    ("lowered", "expected"),
    [
        ([True, False], "1.5"),
        ([False, True], "1.5"),
        ([True, True], "1.4"),
    ],
    ids=["lowered-first", "lowered-second", "both-lowered"],
)
def test_merge_keeps_raise_beside_lowered_version(lowered, expected):
    # each input has a comb field (1.5); change_version keeps 1.4 for it, but
    # an input without that change still writes 1.5, and so does the merge
    inputs = []
    for i, lower in enumerate(lowered):
        obj = PdfWrapper(blank_pdf("1.4")).bulk_create_fields(
            [Fields.TextField(f"name{i}", 1, 50, 50, max_length=4, comb=True)]
        )
        inputs.append(obj.change_version("1.4") if lower else obj)

    merged = PdfArray(inputs).merge().pdf
    assert merged.read().startswith(f"%PDF-{expected}".encode())


def test_merge_keeps_raise_from_read_beside_lowered_version():
    # need_appearances makes read() add an AcroForm (1.2) to the first input;
    # the squiggly annotation (1.4) of the lowered second input doesn't hide it
    first = PdfWrapper(blank_pdf("1.1"), need_appearances=True)
    second = PdfWrapper(blank_pdf("1.1")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.1")
    assert first.read().startswith(b"%PDF-1.2")
    assert second.read().startswith(b"%PDF-1.1")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/NeedAppearances" in merged
    assert merged.startswith(b"%PDF-1.2")


@pytest.mark.parametrize("lowered", [False, True], ids=["usual", "lowered-first"])
def test_merge_skips_settings_it_does_not_use(lowered):
    # the merged PDF uses the first input's settings, so the second input's
    # need_appearances adds no AcroForm (1.2) and doesn't raise the version
    first = PdfWrapper(blank_pdf("1.1"))
    if lowered:
        first.annotate([Annotations.SquigglyAnnotation(1, 10, 10)])
        first.change_version("1.1")
    second = PdfWrapper(blank_pdf("1.1"), need_appearances=True)
    assert second.version == "1.2"

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/AcroForm" not in merged
    assert merged.startswith(b"%PDF-1.1")


@pytest.mark.parametrize("first_sets_it", [False, True], ids=["second", "first"])
def test_merge_with_null_acroform_beside_lowered_version(first_sets_it):
    # the lowered first input makes the merge check each input; the second
    # input's /AcroForm is null, which counts as none
    first = PdfWrapper(blank_pdf("1.1"), need_appearances=first_sets_it)
    first.annotate([Annotations.SquigglyAnnotation(1, 10, 10)])
    first.change_version("1.1")
    second = PdfWrapper(
        with_null_acroform(blank_pdf("1.1")), need_appearances=not first_sets_it
    )

    merged = PdfArray([first, second]).merge().pdf.read()
    # the merged PDF uses the first input's settings
    assert (b"/NeedAppearances" in merged) == first_sets_it


def test_merge_keeps_font_metrics_with_their_input(sample_font_stream):
    # the lowered first input's registered font gets metrics only in its own
    # PDF; the blank second input has no form to add them to
    first = PdfWrapper(blank_pdf("1.1")).register_font("new_font", sample_font_stream)
    first.need_appearances = True
    first.change_version("1.1")

    merged = PdfArray([first, PdfWrapper(blank_pdf("1.1"))]).merge().pdf
    assert merged.read().startswith(b"%PDF-1.1")


def test_merge_keeps_version_set_for_first_input_settings():
    # the first input set 1.1 although need_appearances adds a form (1.2)
    first = PdfWrapper(blank_pdf("1.1"), need_appearances=True).change_version("1.1")

    merged = PdfArray([first, PdfWrapper(blank_pdf("1.1"))]).merge().pdf.read()
    assert b"/NeedAppearances" in merged
    assert merged.startswith(b"%PDF-1.1")


def test_merge_skips_open_action_it_drops():
    # the merged PDF has no open action (JavaScript, 1.3), so the first
    # input's doesn't raise the version beside a lowered second input
    first = PdfWrapper(blank_pdf("1.1"))
    first.on_open_javascript = "app.alert(1);"
    second = PdfWrapper(blank_pdf("1.1")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.1")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/JavaScript" not in merged
    assert merged.startswith(b"%PDF-1.1")


@pytest.mark.parametrize(
    ("on_page", "expected"), [(False, "1.1"), (True, "1.3")], ids=["annotation", "page"]
)
def test_merge_counts_catalog_reference_as_merge_copies_it(on_page, expected):
    # the first input's catalog has an open action (1.3). The merge points an
    # annotation's reference to the catalog at the new catalog, so the action
    # is gone; a page's reference keeps a copy of the old catalog, action
    # included. Only what the merged PDF keeps counts, beside a lowered input
    first = PdfWrapper(with_catalog_reference(blank_pdf("1.1"), on_page))
    first.on_open_javascript = "app.alert(1);"
    second = PdfWrapper(blank_pdf("1.1")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.1")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert (b"/JavaScript" in merged) == on_page
    assert merged.startswith(f"%PDF-{expected}".encode())


def test_merge_skips_appearance_that_read_removes():
    # generated appearances remove the centered field's transparent one
    # (1.4), so it doesn't count beside a lowered second input
    first = PdfWrapper(
        with_transparent_centered_field(text_fields(["a"]), "a"),
        generate_appearance_streams=True,
    )
    first.change_version("1.2")
    second = PdfWrapper(blank_pdf("1.2"))
    second.on_open_javascript = "app.alert(1);"
    second.change_version("1.2")
    assert first.read().startswith(b"%PDF-1.2")

    merged = PdfArray([first, second]).merge().pdf.read()
    assert b"/ca 0.5" not in merged
    assert merged.startswith(b"%PDF-1.2")


def test_merge_counts_first_input_title():
    # the merged PDF keeps the first input's title (1.1), even beside a
    # lowered second input
    first = PdfWrapper(blank_pdf("1.0"), title="Quarterly report")
    second = PdfWrapper(blank_pdf("1.0")).annotate(
        [Annotations.SquigglyAnnotation(1, 10, 10)]
    )
    second.change_version("1.0")

    merged = PdfArray([first, second]).merge().pdf
    assert merged.title == "Quarterly report"
    assert merged.read().startswith(b"%PDF-1.1")


def test_merged_baseline_skips_content_it_drops():
    # the first input's open action (1.3) set its baseline, but the merged
    # PDF drops it, so a field added later (1.2) still raises the version
    first = PdfWrapper(blank_pdf("1.1"))
    first.on_open_javascript = "app.alert(1);"
    first.change_version("1.1")
    merged = PdfArray([first, PdfWrapper(blank_pdf("1.1"))]).merge().pdf
    assert merged.read().startswith(b"%PDF-1.1")

    merged.bulk_create_fields([Fields.TextField("name", 1, 50, 50)])
    assert merged.read().startswith(b"%PDF-1.2")


def test_merged_version_raised_for_added_feature():
    merged = (
        PdfArray([PdfWrapper(blank_pdf("1.1")), PdfWrapper(blank_pdf("1.1"))])
        .merge()
        .pdf
    )
    assert merged.read().startswith(b"%PDF-1.1")

    merged.bulk_create_fields(
        [Fields.TextField("name", 1, 50, 50, max_length=4, comb=True)]
    )
    assert merged.read().startswith(b"%PDF-1.5")


def test_version_leaves_failing_comb_change_to_read(template_stream):
    stream = with_parent_cycle(template_stream, "test")
    # below 1.5, the version getter previews queued comb changes
    obj = PdfWrapper(set_version(stream, get_version(stream), "1.4"))
    widget = obj.widgets["test"]
    widget.comb = True

    assert obj.version == "1.4"
    assert widget.hooks_to_trigger

    with pytest.raises(ValueError, match="the /Parent chain of the field has a cycle"):
        obj.read()
    assert widget.comb is False


@pytest.mark.parametrize(
    ("version", "builtin", "message"),
    [
        # was written as the header
        ("9.9", ValueError, "must be one of '1.0', '1.1', '1.2', '1.3', '1.4', '1.5', '1.6', '1.7', or '2.0', not '9.9'."),
        # failed with an internal AttributeError
        (1.7, TypeError, "must be a string, not float."),
    ],
)  # fmt: skip
def test_reject_change_version(template_stream, version, builtin, message):
    obj = PdfWrapper(template_stream)
    output = obj.read()

    with pytest.raises(InvalidInputError) as error:
        obj.change_version(version)

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == f"change_version argument 'version' {message}"
    assert obj.read() == output


def test_change_version_takes_pdf_version(template_stream):
    # what the CLI's --version option gives
    output = PdfWrapper(template_stream).change_version(PdfVersion.pdf_2_0).read()

    assert output.startswith(b"%PDF-2.0")
