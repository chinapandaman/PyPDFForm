# -*- coding: utf-8 -*-

import os
from io import BytesIO
from unittest.mock import patch

import pytest
from pikepdf import Array, Dictionary, Name, Pdf, Permissions

from PyPDFForm import (
    InvalidInputError,
    InvalidOperationError,
    PdfArray,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm.lib.constants import DA, T, V
from PyPDFForm.lib.template import get_widgets_by_page
from tests.support.builders import (
    below_unnamed_parent,
    get_field,
    put_under_outer,
    save,
    text_fields,
    under_parents,
    with_catalog_extras,
    with_encryption,
    with_key_in_two_trees,
    with_named_targets,
)
from tests.support.checks import (
    assert_error_category,
    describe_encryption,
    get_named_targets,
)


def test_merge_preserve_font_and_data(template_stream, sample_font_stream):
    pdfs = PdfArray()

    for i in range(10):
        obj = PdfWrapper(template_stream).register_font("new_font", sample_font_stream)
        obj.widgets["test"].font = "new_font"
        pdfs.append(obj.fill({"test": f"test_{i}"}))

    result = pdfs.merge().pdf

    for page, widgets in get_widgets_by_page(result.read()).items():
        for widget in widgets:
            if widget[T] == "test":
                assert widget[V] == "test_0"
                assert widget[DA].startswith("/F1")
            elif widget[T].startswith("test-"):
                assert widget[V] == f"test_{page // 3}"
                assert widget[DA].startswith("/F1")


def test_merge(template_stream):
    pdf_list = PdfArray()
    for i in range(20):
        pdf_list.append(
            PdfWrapper(template_stream).fill(
                {
                    "test": f"test_1_{i}",
                    "check": True,
                    "test_2": f"test_2_{i}",
                    "check_2": False,
                    "test_3": f"test_3_{i}",
                    "check_3": True,
                }
            )
        )

    result = pdf_list.merge().pdf
    assert len(result.pages) == 60

    for page, fields in get_widgets_by_page(result.read()).items():
        for field in fields:
            key = field[T]
            if key.startswith("test-"):
                assert field[V] == f"test_1_{int(page / 3)}"
            elif key.startswith("test_2-"):
                assert field[V] == f"test_2_{int(page / 3)}"
            elif key.startswith("test_3-"):
                assert field[V] == f"test_3_{int(page / 3 - 0.5)}"


@pytest.mark.parametrize("version", ["1.7", "2.0"])
@pytest.mark.parametrize("padded", [False, True])
def test_merge_copy_preserves_version(template_stream, version, padded):
    source = PdfWrapper(template_stream).change_version(version)
    source.widgets["test"].font_size = 18
    result = PdfArray([source, PdfWrapper()] if padded else [source]).merge().pdf

    assert result.version == source.version == version
    assert result.read().startswith(f"%PDF-{version}".encode())
    assert result.read() == source.read()


def test_merge_copy_preserves_widget_settings(pdf_samples, image_samples, tmp_path):
    template = os.path.join(
        pdf_samples, "signature", "sample_template_with_signature_overlap.pdf"
    )
    image = os.path.join(image_samples, "small_icon.png")
    expected = PdfWrapper(template)
    expected.widgets["signature"].preserve_aspect_ratio = False
    expected = expected.fill({"signature": image}).read()

    source = PdfWrapper(template)
    source.widgets["signature"].preserve_aspect_ratio = False
    for pdfs in ([source], [source, PdfWrapper()]):
        result = PdfArray(pdfs).merge().pdf
        assert result.widgets["signature"] is not source.widgets["signature"]
        assert result.widgets["signature"].preserve_aspect_ratio is False
        assert result.fill({"signature": image}).read() == expected
    assert "signature" in source.widgets

    script = tmp_path / "script.js"
    script.write_text('app.alert("hello");')
    with open(script) as f:
        source.widgets["signature"].on_hovered_over_javascript = f
        result = PdfArray([source]).merge().pdf
    assert result.widgets["signature"].on_hovered_over_javascript is f


@pytest.mark.parametrize(
    ("merge", "message"),
    [
        (
            lambda obj: PdfArray([obj, 5]).merge(),
            "PdfArray item 1 must be a PdfWrapper, not int.",
        ),
        (
            lambda obj: PdfArray([obj, 5])[:],
            "PdfArray item 1 must be a PdfWrapper, not int.",
        ),
        (
            lambda obj: PdfArray([obj]).merge(fail_on_duplicate_names="yes"),  # type: ignore
            (
                "PdfArray.merge argument 'fail_on_duplicate_names' must be True "
                "or False, not str."
            ),
        ),
    ],
)
def test_reject_merge_of_other_objects(template_stream, merge, message):
    with pytest.raises(InvalidInputError) as error:
        merge(PdfWrapper(template_stream))

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == message


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
def test_merge_renames_copies(
    template_stream, full, assert_catalog_fields, assert_page_ownership
):
    # three copies of a form with "outer.test" and five root fields
    test = "outer.test" if full else "test"
    others = ["check", "test_2", "check_2", "test_3", "check_3"]
    inputs = [
        PdfWrapper(
            put_under_outer(template_stream, ["test"], {}), use_full_widget_name=full
        ).fill({test: f"value {i}", "check": i == 1})
        for i in range(3)
    ]
    before = [(list(each.widgets), each.read()) for each in inputs]

    pdf, names = PdfArray(inputs).merge()

    # "outer" is renamed, so every full name is unique, and without full
    # names, so is "test", whose short name still collides
    assert names == [
        {test: test, **{key: key for key in others}},
        *(
            {
                test: f"outer-{n}.test" if full else f"test-{n}",
                **{key: f"{key}-{n}" for key in others},
            }
            for n in (1, 2)
        ),
    ]
    assert_catalog_fields(
        pdf.read(),
        [f"outer{suffix}.test{'' if full else suffix}" for suffix in ("", "-1", "-2")]
        + [f"{key}{suffix}" for key in others for suffix in ("", "-1", "-2")],
    )
    assert_page_ownership(pdf.read())
    reopened = PdfWrapper(pdf.read(), use_full_widget_name=full)
    for each, mapping in zip(inputs, names, strict=True):
        expected = PdfWrapper(each.read(), use_full_widget_name=full).data
        assert {key: reopened.data[new] for key, new in mapping.items()} == expected

    # the inputs don't change, and the result is a new wrapper
    assert [(list(each.widgets), each.read()) for each in inputs] == before
    assert all(pdf is not each for each in inputs)


@pytest.mark.parametrize(
    ("full", "expected"),
    [(True, {"p2.name": "p2.name"}), (False, {"name": "name-1"})],
    ids=["full", "short"],
)
def test_merge_names_below_other_parents(full, expected):
    # "p1.name" and "p2.name" have the same short name and different full names
    inputs = [
        PdfWrapper(
            under_parents(text_fields([parent], {parent: parent}), [parent], "name"),
            use_full_widget_name=full,
        )
        for parent in ("p1", "p2")
    ]

    pdf, names = PdfArray(inputs).merge(fail_on_duplicate_names=full)

    assert names[1] == expected
    reopened = PdfWrapper(pdf.read(), use_full_widget_name=full)
    assert reopened.data == {
        next(iter(names[0])): "p1",
        **dict.fromkeys(expected.values(), "p2"),
    }


def test_merge_renames_radio_group(template_with_radiobutton_stream):
    # without full names, "outer.radio_1" collides by its short name, and
    # its options are renamed once, as one field
    stream = put_under_outer(template_with_radiobutton_stream, ["radio_1"], {})
    inputs = [PdfWrapper(stream).fill({"radio_1": i}) for i in (0, 1)]

    pdf, names = PdfArray(inputs).merge()

    assert names[1]["radio_1"] == "radio_1-1"
    reopened = PdfWrapper(pdf.read())
    assert (reopened.data["radio_1"], reopened.data["radio_1-1"]) == (0, 1)
    assert reopened.widgets["radio_1-1"].number_of_options == 2


def test_merge_renames_key_below_unnamed_field(template_stream):
    # the full names of "test" and "test_2" start at "inner", below a field
    # without a name below "outer", so renaming "outer" doesn't change them
    stream = below_unnamed_parent(template_stream, ["test", "test_2"])
    inputs = [PdfWrapper(stream, use_full_widget_name=True) for _ in range(2)]
    assert "inner.test" in inputs[0].widgets

    pdf, names = PdfArray(inputs).merge()

    assert (names[1]["inner.test"], names[1]["inner.test_2"]) == (
        "inner-1.test",
        "inner-1.test_2",
    )
    keys = [new for mapping in names for new in mapping.values()]
    assert sorted(PdfWrapper(pdf.read(), use_full_widget_name=True).widgets) == (
        sorted(keys)
    )


def test_merge_skips_names_inputs_have(template_stream):
    # "check" of the first input is renamed "test-1", so the second input's
    # "test" becomes "test-2", and its "check" collides with nothing
    first = PdfWrapper(template_stream)
    first.update_widget_key("check", "test-1").commit_widget_key_updates()

    _, names = PdfArray([first, PdfWrapper(template_stream)]).merge()

    assert (names[1]["test"], names[1]["check"]) == ("test-2", "check")


def test_merge_fields_without_widget_or_name(template_stream):
    # each input has "hidden_business_id", which has no widget and which
    # merging keeps, an unnamed root field that is its own kid, and
    # "test", which has no name and so is keyed None without full names
    with Pdf.open(BytesIO(with_catalog_extras(template_stream))) as pdf:
        del get_field(pdf, "test")["/T"]
        unnamed = pdf.make_indirect(Dictionary())
        unnamed.Kids = Array([unnamed])
        pdf.Root.AcroForm.Fields.append(unnamed)
        stream = save(pdf)
    inputs = [PdfWrapper(stream).fill({None: f"value {i}"}) for i in range(2)]

    pdf, names = PdfArray(inputs).merge()

    assert names[1][None] is None
    assert names[1]["test_2"] == "test_2-1"
    with Pdf.open(BytesIO(pdf.read())) as merged:
        roots = [str(each.get("/T", "")) for each in merged.Root.AcroForm.Fields]
    assert {"group-1", "submit_button-1"} <= set(roots)
    assert {"hidden_business_id", "hidden_business_id-1"} <= set(roots)


@pytest.mark.parametrize("nested", [False, True])
def test_merge_catalog_references(template_stream, nested, assert_catalog_fields):
    source = PdfWrapper(with_catalog_extras(template_stream, hidden_in_group=nested))
    before = source.read()
    merged, names = PdfArray([source] * 3).merge()
    output = merged.read()
    assert source.read() == before
    expected = []
    for suffix in ("", "-1", "-2"):
        expected.extend(
            name + suffix
            for name in ("test", "check", "check_2", "check_3", "submit_button")
        )
        prefix = "group" + suffix + "."
        expected.extend(prefix + name + suffix for name in ("test_2", "test_3"))
        expected.append(
            prefix + "hidden_business_id" if nested else "hidden_business_id" + suffix
        )
    assert_catalog_fields(output, expected)
    with Pdf.open(BytesIO(output)) as pdf:
        form = pdf.Root.AcroForm
        assert len(form.CO) == 9
        for index, suffix in enumerate(("", "-1", "-2")):
            assert "hidden_business_id" not in names[index]
            group = get_field(pdf, "group" + suffix)
            hidden = (
                group.Kids[-1]
                if nested
                else get_field(pdf, "hidden_business_id" + suffix)
            )
            assert hidden.V == "12345"
            for offset, field in enumerate(
                (get_field(pdf, "test" + suffix), group.Kids[0], hidden)
            ):
                assert field.is_indirect
                assert form.CO[3 * index + offset].objgen == field.objgen


def test_merge_catalog_action_and_shared_resource(
    template_stream, assert_page_ownership
):
    with Pdf.open(BytesIO(with_catalog_extras(template_stream))) as pdf:
        field = get_field(pdf, "hidden_business_id")
        field.AA = Dictionary(
            C=Dictionary(S=Name.ResetForm, Fields=["hidden_business_id", field])
        )
        field.Custom = pdf.pages[1].obj
        pdf.Root.AcroForm.DR.Font.Helv.Custom = pdf.pages[2].obj
        field.Shared = pdf.pages[0].Resources.Font.Shared = (
            pdf.Root.AcroForm.DR.Font.Helv
        )
        source = PdfWrapper(save(pdf))
    merged = PdfArray([source, source]).merge().pdf.read()
    assert_page_ownership(merged)
    with Pdf.open(BytesIO(merged)) as pdf:
        field = get_field(pdf, "hidden_business_id-1")
        assert field.Custom.objgen == pdf.pages[4].obj.objgen
        assert pdf.Root.AcroForm.DR.Font.Helv.Custom.objgen == pdf.pages[2].obj.objgen
        assert field.AA.C.Fields[0] == field.T
        assert field.AA.C.Fields[1].objgen == field.objgen
        for index, suffix in ((0, ""), (3, "-1")):
            field = get_field(pdf, "hidden_business_id" + suffix)
            assert field.Shared.objgen == pdf.pages[index].Resources.Font.Shared.objgen


def test_merge_only_catalog_collision(template_stream):
    with Pdf.open(BytesIO(with_catalog_extras(template_stream))) as pdf:
        form = pdf.Root.AcroForm
        hidden = get_field(pdf, "hidden_business_id")
        form.Fields = Array([hidden])
        form.CO = Array([hidden])
        del form["/DR"]
        for page in pdf.pages:
            del page.obj["/Annots"]
        source = PdfWrapper(save(pdf))

    inputs = PdfArray([source, source])
    with pytest.raises(InvalidOperationError, match="hidden_business_id"):
        inputs.merge(fail_on_duplicate_names=True)
    merged, names = inputs.merge()
    assert names == [{}, {}]
    with Pdf.open(BytesIO(merged.read())) as pdf:
        form = pdf.Root.AcroForm
        assert [str(field.T) for field in form.Fields] == [
            "hidden_business_id",
            "hidden_business_id-1",
        ]
        assert [field.objgen for field in form.CO] == [
            field.objgen for field in form.Fields
        ]


@pytest.mark.parametrize(
    ("key", "invalid"),
    [
        ("/CO", lambda pdf: Dictionary()),
        ("/CO", lambda pdf: Array([pdf.pages[0].obj])),
        ("/Fields", lambda pdf: Array([*pdf.Root.AcroForm.Fields, "invalid"])),
    ],
)
def test_merge_rejects_invalid_catalog(template_stream, key, invalid):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        pdf.Root.AcroForm[key] = invalid(pdf)
        source = PdfWrapper(save(pdf))
    before = source.read()
    with pytest.raises(UnsupportedFeatureError, match=f"/AcroForm{key}"):
        PdfArray([source, PdfWrapper(template_stream)]).merge()
    assert source.read() == before


def test_merge_raises_for_collisions(template_stream):
    inputs = [
        PdfWrapper(template_stream),
        PdfWrapper(text_fields(["other"])),
        PdfWrapper(template_stream),
    ]
    before = [(list(each.widgets), each.read()) for each in inputs]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge(fail_on_duplicate_names=True)

    assert_error_category(error.value, InvalidOperationError, ValueError)
    assert str(error.value) == (
        "PdfArray.merge argument 'fail_on_duplicate_names' is True, but fields "
        "have the same names as an earlier input's: input 2 has 'test', "
        "'check', 'test_2', 'check_2', 'test_3', 'check_3'."
    )
    assert [(list(each.widgets), each.read()) for each in inputs] == before


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
def test_merge_raises_for_collisions_renaming_would_avoid(full):
    # renaming the second input's "a" also renames its field "a.x" to "a-1.x",
    # so the third input's "a.x" no longer collides; failing compares the
    # inputs as they are, so the error lists both collisions
    inputs = [
        PdfWrapper(text_fields(names), use_full_widget_name=full)
        for names in (["a"], ["a", "a.x"], ["a.x"])
    ]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge(fail_on_duplicate_names=True)
    _, names = PdfArray(inputs).merge()

    assert str(error.value) == (
        "PdfArray.merge argument 'fail_on_duplicate_names' is True, but fields "
        "have the same names as an earlier input's: input 1 has 'a'; input 2 "
        "has 'a.x'."
    )
    assert names == [{"a": "a"}, {"a": "a-1", "a.x": "a-1.x"}, {"a.x": "a.x"}]


@pytest.mark.parametrize(
    ("full", "expected"),
    [
        (False, {"a.x": "a-1.x", "q": "q"}),
        (True, {"a.x": "a-1.x", "a.y.q": "a-1.y.q"}),
    ],
    ids=["short", "full"],
)
def test_merge_reports_roots_with_part_of_a_key(full, expected):
    # both inputs have a field named "a.x" and a root "a.y" with the kid "p"
    # and then "q"; renaming "a" for the key "a.x" also renames "a.y", but the
    # error reports "a.y" too, since it isn't the start of "a.x"
    stream = text_fields(["a.x", "a.y"])
    inputs = [
        PdfWrapper(under_parents(stream, ["a.y"], kid), use_full_widget_name=full)
        for kid in ("p", "q")
    ]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge(fail_on_duplicate_names=True)
    _, names = PdfArray(inputs).merge()

    assert str(error.value).endswith("input 1 has 'a.x', 'a.y'.")
    assert names[1] == expected


def test_reject_merge_of_lookup_modes(template_stream):
    # a key can't always name the same fields in both modes, such as a short
    # name that fills "p1.name" and "p2.name"; an empty input has no keys
    inputs = [
        PdfWrapper(use_full_widget_name=True),
        PdfWrapper(template_stream),
        PdfWrapper(template_stream, use_full_widget_name=True),
    ]
    before = [(list(each.widgets), each.read()) for each in inputs]

    with pytest.raises(InvalidInputError) as error:
        PdfArray(inputs).merge()

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        "PdfArray.merge needs one use_full_widget_name, but item 1 has "
        "False and item 2 has True."
    )
    assert [(list(each.widgets), each.read()) for each in inputs] == before


@pytest.mark.parametrize("fails", [False, True], ids=["rename", "fail"])
def test_merge_keeps_queued_changes(template_stream, fails):
    # the second input has a queued tooltip, which the merged PDF gets and the
    # input keeps queued, also when merging raises; committing would clear it
    first = PdfWrapper(template_stream)
    second = PdfWrapper(template_stream)
    second.widgets["test"].tooltip = "queued"
    queued = list(second.widgets["test"].hooks_to_trigger)

    if fails:
        with pytest.raises(InvalidOperationError):
            PdfArray([first, second]).merge(fail_on_duplicate_names=True)
    else:
        pdf, names = PdfArray([first, second]).merge()
        assert PdfWrapper(pdf.read()).widgets[names[1]["test"]].tooltip == "queued"
        assert PdfWrapper(pdf.read()).widgets["test"].tooltip is None

    assert second.widgets["test"].hooks_to_trigger == queued

    # a single input is copied with the change
    pdf, _ = PdfArray([second]).merge()
    assert second.widgets["test"].hooks_to_trigger == queued
    assert PdfWrapper(pdf.read()).widgets["test"].tooltip == "queued"
    # and reading the input still writes it
    assert PdfWrapper(second.read()).widgets["test"].tooltip == "queued"


@pytest.mark.parametrize("fails", [False, True], ids=["success", "late_failure"])
def test_merge_keeps_first_input_option_cancellable(
    sample_template_with_dropdown, fails
):
    first = PdfWrapper(sample_template_with_dropdown, title="First")
    widget = first.widgets["dropdown_1"]
    choices = widget.choices
    widget.value = "added option"
    state = widget.save_state()
    before = vars(first)["_stream"]
    inputs = PdfArray([first, PdfWrapper(sample_template_with_dropdown)])

    if fails:
        with (
            patch.object(PdfWrapper, "_set_merged_versions", side_effect=RuntimeError),
            pytest.raises(RuntimeError),
        ):
            inputs.merge()
    else:
        merged = PdfWrapper(inputs.merge().pdf.read())
        assert merged.title == "First"
        assert "added option" in merged.widgets["dropdown_1"].choices

    assert vars(first)["_stream"] is before
    assert first.widgets["dropdown_1"] is widget
    assert widget.save_state() == state
    widget.value = None
    assert PdfWrapper(first.read()).widgets["dropdown_1"].choices == choices


@pytest.mark.parametrize("earlier", ["key", "root"])
def test_merge_keeps_fields_of_a_key_together(template_stream, earlier):
    # the second input's root "test" and "test_2.test" are text fields that the
    # short name "test" fills together; the first input has the key "test", or
    # a root "test" whose field has the short name "x"
    first = PdfWrapper(
        template_stream
        if earlier == "key"
        else under_parents(template_stream, ["test"], "x")
    )
    second = PdfWrapper(under_parents(template_stream, ["test_2"], "test"))

    pdf, names = PdfArray([first, second]).merge()

    assert names[1]["test"] == "test-1"
    filled = PdfWrapper(pdf.read()).fill({"test-1": "both"})
    data = PdfWrapper(filled.read(), use_full_widget_name=True).data
    assert (data["test-1"], data["test_2-1.test-1"]) == ("both", "both")


def test_merge_renames_a_name_throughout_an_input(template_stream):
    # the second input's "inner.test" fills "test" below an unnamed field and
    # the root "inner"'s "test"; renaming "inner" for the colliding
    # "inner.test_2" renames both fields named "inner", so it still fills both
    inputs = [
        PdfWrapper(
            below_unnamed_parent(template_stream, ["test_2"]),
            use_full_widget_name=True,
        ),
        PdfWrapper(with_key_in_two_trees(template_stream), use_full_widget_name=True),
    ]
    assert sorted(inputs[1].widgets) == sorted(
        ["inner.test", "inner.test_2", "check", "check_2", "check_3"]
    )

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge(fail_on_duplicate_names=True)
    # the colliding keys, and then "outer", the root whose name collides
    assert str(error.value).endswith(
        "input 1 has 'check', 'inner.test_2', 'check_2', 'check_3', 'outer'."
    )

    pdf, names = PdfArray(inputs).merge()

    assert names[1] == {
        "inner.test": "inner-1.test",
        "inner.test_2": "inner-1.test_2",
        "check": "check-1",
        "check_2": "check_2-1",
        "check_3": "check_3-1",
    }
    filled = PdfWrapper(pdf.read(), use_full_widget_name=True).fill(
        {"inner-1.test": "both"}
    )
    with Pdf.open(BytesIO(filled.read())) as merged:
        values = [
            str(annot.get("/V"))
            for page in merged.pages
            for annot in page.get("/Annots", [])
            if str(annot.get("/T")) == "test" and "/Parent" in annot
        ]
    # the two fields named "test" below the second input's "inner-1" fields
    assert values == ["both", "both"]


def test_merge_skips_new_names_in_dotted_names():
    # the first input has fields named "a" and "a-1.x", and the second's root
    # "a" has a kid "x", so renaming the root "a-1" would give the key "a-1.x"
    first = text_fields(["a", "a-1.x"], {"a": "root", "a-1.x": "dotted"})
    second = text_fields(["a"], {"a": "nested"})
    inputs = [
        PdfWrapper(first, use_full_widget_name=True),
        PdfWrapper(under_parents(second, ["a"], "x"), use_full_widget_name=True),
    ]

    pdf, names = PdfArray(inputs).merge()

    assert names == [{"a": "a", "a-1.x": "a-1.x"}, {"a.x": "a-2.x"}]
    assert PdfWrapper(pdf.read(), use_full_widget_name=True).data == {
        "a": "root",
        "a-1.x": "dotted",
        "a-2.x": "nested",
    }


def test_merge_renames_parts_of_dotted_names():
    # the second input's key "a.x" fills a field named "a.x" and "x" below a
    # root "a"; the first input's root "a" makes "a" collide, and it is
    # replaced in both names, so "a-1.x" still fills both
    inputs = [
        PdfWrapper(text_fields(["a"]), use_full_widget_name=True),
        PdfWrapper(
            under_parents(text_fields(["a.x", "a"]), ["a"], "x"),
            use_full_widget_name=True,
        ),
    ]
    assert list(inputs[1].widgets) == ["a.x"]

    pdf, names = PdfArray(inputs).merge()

    assert names == [{"a": "a"}, {"a.x": "a-1.x"}]
    filled = PdfWrapper(pdf.read(), use_full_widget_name=True).fill({"a-1.x": "after"})
    with Pdf.open(BytesIO(filled.read())) as merged:
        widgets = [
            (str(annot.T), str(annot.get("/V", "")))
            for page in merged.pages
            for annot in page.Annots
        ]
    assert widgets == [("a", ""), ("a-1.x", "after"), ("x", "after")]


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
def test_merge_renames_first_part_after_periods(full):
    # ".x" starts with an empty part, so its first part that isn't, "x", is
    # renamed
    inputs = [
        PdfWrapper(text_fields([".x"], {".x": value}), use_full_widget_name=full)
        for value in ("first", "second")
    ]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge(fail_on_duplicate_names=True)
    assert str(error.value).endswith("input 1 has '.x'.")
    pdf, names = PdfArray(inputs).merge()

    assert names == [{".x": ".x"}, {".x": ".x-1"}]
    assert PdfWrapper(pdf.read(), use_full_widget_name=full).data == {
        ".x": "first",
        ".x-1": "second",
    }


@pytest.mark.parametrize("full", [False, True], ids=["short", "full"])
@pytest.mark.parametrize("shape", ["field", "root"])
def test_reject_merge_of_names_with_only_periods(full, shape):
    # a field named ".", or a root "." with the kid "a" and then "b", which
    # has no part to rename
    stream = text_fields(["."])
    inputs = [
        PdfWrapper(
            under_parents(stream, ["."], kid) if shape == "root" else stream,
            use_full_widget_name=full,
        )
        for kid in ("a", "b")
    ]
    before = [(list(each.widgets), each.read()) for each in inputs]

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge(fail_on_duplicate_names=True)
    assert str(error.value).endswith("input 1 has '.'.")
    with pytest.raises(UnsupportedFeatureError) as error:
        PdfArray(inputs).merge()

    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    assert str(error.value) == (
        "PdfArray.merge can't rename a name or key with only periods, "
        "but these collide with an earlier input's: input 1 has '.'."
    )
    assert [(list(each.widgets), each.read()) for each in inputs] == before


@pytest.mark.parametrize("full", [True, False], ids=["full", "short"])
def test_merge_pages_of_nested_form(template_stream, full):
    # the stored PDF of a page has no /AcroForm, so the root "outer" of each
    # page's fields is found from its widgets
    form = PdfWrapper(
        put_under_outer(template_stream, ["test", "test_2"], {}),
        use_full_widget_name=full,
    )
    pages = [form.pages[0], form.pages[1]]

    with pytest.raises(InvalidOperationError):
        PdfArray(pages).merge(fail_on_duplicate_names=True)
    pdf, names = PdfArray(pages).merge()

    test_2 = "outer.test_2" if full else "test_2"
    assert names[1] == {
        test_2: "outer-1.test_2" if full else "test_2",
        "check_2": "check_2",
    }
    with Pdf.open(BytesIO(pdf.read())) as merged:
        roots = [str(each.get("/T")) for each in merged.Root.AcroForm.Fields]
    assert roots == ["outer", "check", "outer-1", "check_2"]


def test_merge_pages(template_stream, sample_font_stream, data_dict):
    form = (
        PdfWrapper(template_stream, need_appearances=True)
        .register_font("new_font", sample_font_stream)
        .fill(data_dict)
    )
    pages = form.pages

    # the pages have different fields, and the result has the first one's
    # user parameters and fonts
    pdf, names = pages.merge()
    assert names == [{key: key for key in page.widgets} for page in pages]
    assert PdfWrapper(pdf.read()).data == PdfWrapper(form.read()).data
    assert getattr(pdf, "need_appearances")
    # pages keep the fonts of the form's /DR that their fields use, and the
    # registered one, which also has its own name
    assert set(pages[0].fonts) >= {"Arial", "LiberationSerif-BoldItalic", "new_font"}
    assert pdf.fonts == pages[0].fonts

    # the first page, and a slice that starts with it
    inputs = [pages[0], pages[0:2]]
    pdf, names = PdfArray(inputs).merge()
    assert names[1] == {
        "test": "test-1",
        "check": "check-1",
        "test_2": "test_2",
        "check_2": "check_2",
    }
    reopened = PdfWrapper(pdf.read())
    for each, mapping in zip(inputs, names, strict=True):
        expected = PdfWrapper(each.read()).data
        assert {key: reopened.data[new] for key, new in mapping.items()} == expected


def test_merge_empty_and_one_item(template_stream, sample_font_stream, data_dict):
    pdf, names = PdfArray().merge()
    assert (pdf.read(), names) == (b"", [])

    empty = PdfWrapper()
    pdf, names = PdfArray([empty]).merge()
    assert pdf is not empty
    assert (pdf.read(), names) == (b"", [{}])

    source = (
        PdfWrapper(template_stream, need_appearances=True)
        .register_font("new_font", sample_font_stream)
        .fill(data_dict)
    )
    for inputs in ([source], [PdfWrapper(), source, PdfWrapper()]):
        pdf, names = PdfArray(inputs).merge()
        assert pdf is not source
        assert getattr(pdf, "need_appearances")
        assert pdf.fonts == source.fonts
        assert pdf.read() == source.read()
        assert PdfArray([pdf]).merge().pdf.read() == source.read()
        assert pdf.data == source.data
        assert len(pdf.pages) == len(source.pages)
        assert names == [
            {key: key for key in each.widgets} if each is source else {}
            for each in inputs
        ]

        pdf.fill({"test": "changed"})
        assert source.data["test"] == data_dict["test"]

    # the copy keeps a queued rename
    source.update_widget_key("test_2", "renamed")
    pdf, _ = PdfArray([source]).merge()
    pdf.commit_widget_key_updates()
    assert "renamed" in pdf.widgets
    assert "test_2" in source.widgets


def test_merge_leaves_out_queued_renames():
    inputs = [PdfWrapper(text_fields([name])) for name in ("a", "b")]
    for each, key in zip(inputs, ("a", "b"), strict=True):
        each.update_widget_key(key, f"{key}_renamed")

    pdf, names = PdfArray(inputs).merge()

    assert list(pdf.widgets) == ["a", "b"]
    assert names == [{"a": "a"}, {"b": "b"}]
    # they stay queued on the inputs
    for each, key in zip(inputs, ("a", "b"), strict=True):
        assert list(each.commit_widget_key_updates().widgets) == [f"{key}_renamed"]


def test_merge_one_wrapper_twice():
    obj = PdfWrapper(text_fields(["a"], {"a": "value"}))

    pdf, names = PdfArray([obj, obj]).merge()

    assert pdf.data == {"a": "value", "a-1": "value"}
    assert names == [{"a": "a"}, {"a": "a-1"}]
    assert list(obj.widgets) == ["a"]


@pytest.mark.parametrize("full", [True, False], ids=["full", "short"])
def test_merge_keeps_action_targets(full):
    form = put_under_outer(text_fields(["x", "y"]), ["x"], {})
    targets = (["outer.x", "y", "unknown"], "outer.x", ["outer"])
    inputs = [
        PdfWrapper(with_named_targets(form, *targets), use_full_widget_name=full)
        for _ in range(2)
    ]

    pdf, _ = PdfArray(inputs).merge()

    # the first input's actions act on its own fields, and the second's on its
    x = "outer-1.x" if full else "outer-1.x-1"
    assert get_named_targets(pdf.read()) == [
        *targets,
        [x, "y-1", "unknown"],
        x,
        ["outer-1"],
    ]


@pytest.mark.parametrize("dotted_first", [True, False])
def test_merge_full_names_that_collide_without_keys(dotted_first):
    # "a.b" and "b" below "a" have different keys and root names, and one full
    # name, so reopening the PDF with full names would hide one of them
    inputs = [
        PdfWrapper(text_fields(["a.b"], {"a.b": "dotted"})),
        PdfWrapper(under_parents(text_fields(["a"], {"a": "nested"}), ["a"], "b")),
    ]
    values = ["dotted", "nested"]
    if not dotted_first:
        inputs.reverse()
        values.reverse()

    with pytest.raises(InvalidOperationError) as error:
        PdfArray(inputs).merge(fail_on_duplicate_names=True)
    pdf, names = PdfArray(inputs).merge()

    assert str(error.value) == (
        "PdfArray.merge argument 'fail_on_duplicate_names' is True, but fields "
        "have the same names as an earlier input's: input 1 has 'a.b'."
    )
    assert names == (
        [{"a.b": "a.b"}, {"b": "b"}] if dotted_first else [{"b": "b"}, {"a.b": "a-1.b"}]
    )
    reopened = PdfWrapper(pdf.read(), use_full_widget_name=True)
    assert reopened.data == dict(zip(["a.b", "a-1.b"], values, strict=True))


def test_merge_keeps_first_encryption():
    # each encrypted form has its own owner password and permissions; the
    # merged PDF has the first one's
    first = with_encryption(text_fields(["a"]), owner="first")
    second = with_encryption(
        text_fields(["b"]),
        revision=4,
        owner="second",
        allow=Permissions(modify_other=False),
    )

    merged = (
        PdfArray(
            [PdfWrapper(text_fields(["c"])), PdfWrapper(first), PdfWrapper(second)]
        )
        .merge()
        .pdf.read()
    )
    assert describe_encryption(merged, "first") == describe_encryption(first, "first")


def test_merge_one_encrypted_form_keeps_encryption():
    # with one form that isn't empty, the merged PDF is a copy of it
    stream = with_encryption(text_fields(["a"]))

    merged = PdfArray([PdfWrapper(), PdfWrapper(stream)]).merge().pdf.read()
    assert describe_encryption(merged) == describe_encryption(stream)
