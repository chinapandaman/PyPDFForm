import copy
import logging
import os
import pickle
from io import BytesIO

import pytest
from pikepdf import Name

from PyPDFForm import (
    Annotations,
    CacheControl,
    Fields,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfArray,
    PdfWrapper,
    RawElements,
    UnsupportedFeatureError,
)
from PyPDFForm._lib.backends.pypdf.adapter import read_pdf
from PyPDFForm._lib.core.pdf_names import Parent
from PyPDFForm._lib.pdf.fields import inheritance
from PyPDFForm._lib.pdf.fields.graph import FieldGraph
from PyPDFForm._lib.pdf.fields.signatures import find_signed_fields
from PyPDFForm._lib.pdf.form_fonts import load_form
from PyPDFForm._lib.wrapper.core import WrapperCore
from tests.support.builders import (
    get_fingerprint,
    make_batch_signed,
    make_signed,
    rename_font,
    signature_value,
    under_named_chain,
    with_encryption,
    with_field_entry,
    with_form_entry,
    with_inline_signature,
    with_raw_names,
    with_signature,
    with_signature_field,
    with_split_widgets,
    with_value_above,
)
from tests.support.checks import (
    assert_error_category,
    assert_signed_revisions,
    inject_write_failure,
)

SIGNED = "since the PDF is signed and its signature covers its bytes as they are"
MODES = {
    "default": {},
    "need-appearances": {"need_appearances": True},
    "generate-appearance-streams": {"generate_appearance_streams": True},
}

# each call that changes the PDF, whatever its arguments, with a font file
EDITS = {
    "fill": lambda pdf, _: pdf.fill({"test_1": "new"}),
    "fill-nothing": lambda pdf, _: pdf.fill({}),
    "fill-none": lambda pdf, _: pdf.fill({"test_1": None}),
    "fill-missing-key": lambda pdf, _: pdf.fill({"missing": "new"}),
    "fill-readonly": lambda pdf, _: pdf.fill({}, readonly=True),
    "fill-invalid": lambda pdf, _: pdf.fill("not a mapping"),
    "create": lambda pdf, _: pdf.bulk_create_fields(
        [Fields.TextField(name="new", page_number=1, x=10, y=10)]
    ),
    "rename": lambda pdf, _: pdf.update_widget_key("test_1", "new"),
    "commit-renames": lambda pdf, _: pdf.commit_widget_key_updates(),
    "remove": lambda pdf, _: pdf.remove_fields(["test_1"]),
    "remove-nothing": lambda pdf, _: pdf.remove_fields([]),
    "draw": lambda pdf, _: pdf.draw([RawElements.RawText("text", 1, 10, 10)]),
    "annotate": lambda pdf, _: pdf.annotate([Annotations.TextAnnotation(1, 10, 10)]),
    "register-font": lambda pdf, font: pdf.register_font("new_font", font),
    "register-invalid-font": lambda pdf, _: pdf.register_font("new", b"no font"),
    "change-version": lambda pdf, _: pdf.change_version("1.7"),
    "keep-version": lambda pdf, _: pdf.change_version(pdf.version),
    "coordinate-grid": lambda pdf, _: pdf.generate_coordinate_grid(),
    "title": lambda pdf, _: setattr(pdf, "title", "new"),
    "title-none": lambda pdf, _: setattr(pdf, "title", None),
    "javascript": lambda pdf, _: setattr(pdf, "on_open_javascript", "app.alert(1)"),
}

# a property of each widget type with a hook, or its value, and a value it
# accepts in a PDF that isn't signed; "current" assigns the value it has
WIDGET_EDITS = [
    ("test_1", "readonly", True),
    ("test_1", "readonly", "current"),
    ("test_1", "required", True),
    ("test_1", "hidden", True),
    ("test_1", "tooltip", "tip"),
    ("test_1", "tooltip", None),
    ("test_1", "x", 10),
    ("test_1", "width", "current"),
    ("test_1", "on_focused_javascript", "app.alert(1)"),
    ("test_1", "font", "Courier"),
    ("test_1", "font_size", 12),
    ("test_1", "font_color", (1, 0, 0)),
    ("test_1", "alignment", 1),
    ("test_1", "max_length", 5),
    ("test_1", "comb", True),
    ("test_1", "multiline", True),
    ("test_1", "value", "new"),
    ("check_1", "size", 20),
    ("check_1", "value", True),
    ("radio_1", "value", 0),
    ("dropdown_1", "choices", ["a", "b"]),
    ("dropdown_1", "value", 0),
    ("dropdown_1", "value", "new option"),
    ("signature", "readonly", True),
    ("signature", "value", b"image"),
]


@pytest.fixture
def unsigned_form(pdf_samples):
    # a form with a field of each type that PyPDFForm fills
    with open(
        os.path.join(pdf_samples, "dropdown", "sample_template_with_dropdown.pdf"), "rb"
    ) as f:
        return with_signature_field(f.read())


@pytest.fixture(params=["one", "batch"])
def signing(request, unsigned_form):
    # the form to sign, and the key of each field to sign and its signer's
    # fingerprint, in order: one field, as sign_field signs it, or a second
    # field added and both signed in one fill, as #2395 signs them
    signers = [("signature", get_fingerprint("Jane Roe"))]
    if request.param == "one":
        return unsigned_form, signers
    second = Fields.SignatureField("second", 1, 300, 50, width=200, height=60)
    return (
        PdfWrapper(unsigned_form).bulk_create_fields([second]).read(),
        [*signers, ("second", get_fingerprint("John Doe"))],
    )


@pytest.fixture
def signed_form(signing):
    template, signers = signing
    if len(signers) == 1:
        return make_signed(template)
    return make_batch_signed(template)


def _assert_signed_error(error, message):
    assert_error_category(error, InvalidOperationError, ValueError)
    assert str(error) == f"{message}, {SIGNED}. Use an unsigned copy instead."


def _states(pdf):
    # what every widget holds, to check that a rejected change kept it; a
    # deep copy, so a list changed in place, such as a radio group's x, shows
    return copy.deepcopy(
        {key: widget.save_state() for key, widget in pdf.widgets.items()}
    )


@pytest.mark.parametrize(
    ("build", "loading_changes"),
    [
        pytest.param(make_signed, False, id="signed-by-pypdfform"),
        pytest.param(
            lambda template: make_signed(with_split_widgets(template, "signature", 1)),
            False,
            id="field-holds-widget",
        ),
        pytest.param(
            lambda template: with_value_above(
                template, ["signature"], signature_value()
            ),
            False,
            id="value-of-parent",
        ),
        pytest.param(
            lambda template: with_field_entry(template, "signature", "/V", "x"),
            False,
            id="string-value",
        ),
        pytest.param(
            lambda template: with_value_above(template, ["signature"], "x"),
            False,
            id="string-value-of-parent",
        ),
        pytest.param(
            lambda template: with_field_entry(
                template, "signature", "/V", signature_value(Name.DocTimeStamp)
            ),
            False,
            id="document-timestamp",
        ),
        pytest.param(
            lambda template: with_encryption(
                with_field_entry(template, "signature", "/V", signature_value())
            ),
            True,
            id="encrypted",
        ),
        pytest.param(
            lambda template: with_raw_names(
                with_field_entry(template, "signature", "/V", signature_value()),
                rename_font("/Helv", "/AAAA"),
                {"/AAAA": b"/A\xe9AA"},
            ),
            True,
            id="font-name-not-utf-8",
        ),
        pytest.param(lambda _: with_inline_signature(), True, id="inline-field"),
    ],
)
def test_signed_pdf_keeps_bytes(sample_template_with_signature, build, loading_changes):
    # a field holds a signature, its own or its parent's, whoever made it and
    # whatever loading changes, such as decrypting, renaming a font whose name
    # isn't UTF-8 or sharing an inline field; nothing checks the signature,
    # so any value of a signature field, its own or inherited, is one
    signed = build(sample_template_with_signature)
    loaded = load_form(signed)

    assert loaded.signed
    assert (loaded.stream != signed) is loading_changes
    for options in MODES.values():
        pdf = PdfWrapper(signed, **options)
        dest = BytesIO()
        pdf.write(dest)
        assert pdf.read() == dest.getvalue() == pdf.read() == signed
        with pytest.raises(InvalidOperationError):
            pdf.fill({})


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda template: template, id="empty-signature-field"),
        pytest.param(
            lambda template: with_form_entry(template, "/SigFlags", 3),
            id="signature-flags",
        ),
        pytest.param(with_signature, id="usage-rights"),
    ],
)
def test_unsigned_pdf_can_change(sample_template_with_signature, build):
    # signature flags, a signature field without a value and usage rights
    # (/Perms) alone don't make a PDF signed
    stream = build(sample_template_with_signature)

    assert not load_form(stream).signed
    pdf = PdfWrapper(stream, title="new")
    pdf.widgets["signature"].readonly = True
    pdf.fill({})
    assert pdf.title == "new"
    assert PdfWrapper(pdf.read()).widgets["signature"].readonly is True
    assert isinstance(pdf.pages[0], PdfWrapper)
    assert PdfArray([pdf]).merge().pdf.read()


@pytest.mark.parametrize("value", [None, "x"], ids=["unsigned", "value-at-top"])
def test_detection_reads_each_parent_once(
    sample_template_with_signature, monkeypatch, value
):
    # the signature field is below a chain of 256 named fields, the top one
    # with or without a value; finding signatures reads the /Parent of each
    # field once for /FT and once for /V, not the chain above each field again
    stream = under_named_chain(sample_template_with_signature, "signature", 256)
    if value is not None:
        stream = with_field_entry(stream, "level_1", "/V", value)
    graph = FieldGraph.discover(read_pdf(stream))
    reads = []
    original = inheritance.get_dictionary

    def counting(obj, key):
        reads.append(key)
        return original(obj, key)

    monkeypatch.setattr(inheritance, "get_dictionary", counting)

    found = find_signed_fields(graph)

    chain = ".".join(f"level_{level}" for level in range(1, 257))
    assert [node.full_key for node in found] == (
        [] if value is None else [f"{chain}.signature"]
    )
    assert len(graph.nodes) > 256
    assert reads.count(Parent) <= 2 * len(graph.nodes)


def test_overlap_sample_can_change(pdf_samples):
    # it has an empty signature field and /SigFlags 1
    pdf = PdfWrapper(
        os.path.join(
            pdf_samples, "signature", "sample_template_with_signature_overlap.pdf"
        )
    )

    pdf.fill({})
    assert isinstance(pdf.pages[0], PdfWrapper)


@pytest.mark.parametrize("options", MODES.values(), ids=MODES)
def test_signed_pdf_reads_and_writes_signed_bytes(
    signing, signed_form, tmp_path, options
):
    # the appearance options don't change the signed bytes, set when the PDF
    # is opened or later, and a reopened PDF reads the same
    pdf = PdfWrapper(signed_form, **options)
    path = tmp_path / "output.pdf"
    path.write_bytes(b"old")

    pdf.write(path)
    pdf.write(path)
    stream = BytesIO()
    pdf.write(stream)
    pdf.need_appearances = True
    pdf.generate_appearance_streams = True

    for output in (pdf.read(), path.read_bytes(), stream.getvalue()):
        assert output == signed_form
    reopened = PdfWrapper(path, **options)
    assert reopened.read() == signed_form
    assert_signed_revisions(reopened.read(), signing[1])


def test_signed_pdf_ignores_caches(signed_form):
    # the signed bytes aren't the output cache's, so clearing or disabling
    # caches keeps them
    pdf = PdfWrapper(signed_form)
    pdf.read()

    CacheControl.clear()
    assert pdf.read() == signed_form
    try:
        CacheControl.disable()
        assert pdf.read() == signed_form
        assert PdfWrapper(signed_form).read() == signed_form
    finally:
        CacheControl.enable()


def test_signed_pdf_can_be_inspected(signing, signed_form, monkeypatch):
    # reading what the PDF holds changes nothing and processes no output,
    # even for the version; the signed fields have no value to fill again,
    # and no sample
    pdf = PdfWrapper(signed_form)
    unsigned = PdfWrapper(signing[0])
    samples = unsigned.sample_data
    for key, _ in signing[1]:
        del samples[key]
    monkeypatch.setattr(
        WrapperCore, "_egress", lambda *_: pytest.fail("output was processed")
    )

    assert pdf.data == unsigned.data
    assert pdf.data["signature"] is None
    assert pdf.schema == unsigned.schema
    assert pdf.sample_data == samples
    assert pdf.fonts == unsigned.fonts
    assert pdf.title == unsigned.title
    assert pdf.on_open_javascript == unsigned.on_open_javascript
    assert pdf.version == signed_form[5:8].decode()
    assert len(pdf.pages) == len(unsigned.pages)
    pdf.use_full_widget_name = True
    assert pdf.read() == signed_form


@pytest.mark.parametrize(
    ("build", "signed"),
    [
        pytest.param(make_signed, "signature", id="signed-by-pypdfform"),
        pytest.param(
            lambda form: make_signed(with_split_widgets(form, "signature", 1)),
            "signature",
            id="field-holds-widget",
        ),
        pytest.param(
            lambda form: with_value_above(form, ["signature"], signature_value()),
            "signature",
            id="value-of-parent",
        ),
        pytest.param(
            lambda form: with_field_entry(
                with_split_widgets(form, "signature", 1),
                "signature",
                "/V",
                signature_value(),
                inside=("/Kids", 0),
            ),
            "signature",
            id="value-of-widget",
        ),
        pytest.param(
            lambda form: with_field_entry(form, "test_1", "/V", signature_value()),
            "test_1",
            id="text-field",
        ),
        pytest.param(
            lambda form: with_field_entry(
                with_split_widgets(form, "test_1", 1),
                "test_1",
                "/V",
                signature_value(),
            ),
            "test_1",
            id="text-field-holds-widget",
        ),
    ],
)
@pytest.mark.parametrize("full_names", [False, True], ids=["short", "full"])
def test_signed_field_has_no_sample(unsigned_form, build, signed, full_names):
    # the field that holds a signature, or whose widget does, has no sample,
    # since its signature is final; the other fields keep theirs, including
    # a signature field without a signature
    pdf = PdfWrapper(
        build(with_signature_field(unsigned_form, "other")),
        use_full_widget_name=full_names,
    )
    (key,) = [
        each for each in pdf.widgets if each is not None and each.endswith(signed)
    ]

    assert pdf.sample_data == {
        each: widget.sample_value for each, widget in pdf.widgets.items() if each != key
    }
    assert pdf.sample_data["other"] == os.path.expanduser(
        "~/Downloads/sample_digital_id.p12"
    )


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(
            lambda _: with_inline_signature(inline_value=False),
            id="value-of-inline-field-copy",
        ),
        pytest.param(
            lambda template: with_encryption(make_signed(template)), id="encrypted"
        ),
    ],
)
@pytest.mark.parametrize("full_names", [False, True], ids=["short", "full"])
def test_loaded_signed_field_has_no_sample(
    sample_template_with_signature, build, full_names, caplog
):
    # loading changes the PDF: it shares an inline widget with its copy in
    # /Fields, which alone holds the signature, or it decrypts the PDF. The
    # field holds a signature in the PDF as loaded, which built the widgets,
    # so it has no sample, and the PDF isn't decrypted again, which makes
    # pypdf warn about the padding of this signature
    pdf = PdfWrapper(
        build(sample_template_with_signature), use_full_widget_name=full_names
    )
    assert pdf.widgets["signature"].sample_value is not None

    with caplog.at_level(logging.WARNING):
        assert pdf.sample_data == {}

    assert caplog.records == []


@pytest.mark.parametrize("edit", EDITS.values(), ids=EDITS)
def test_signed_pdf_rejects_edits(signed_form, sample_font_stream, edit):
    # before anything changes, even with no effect or invalid arguments
    pdf = PdfWrapper(signed_form)
    widgets = dict(pdf.widgets)
    states = _states(pdf)
    title, script = pdf.title, pdf.on_open_javascript

    with pytest.raises(InvalidOperationError) as error:
        edit(pdf, sample_font_stream)

    assert_error_category(error.value, InvalidOperationError, ValueError)
    assert SIGNED in str(error.value)
    assert pdf.widgets == widgets
    assert all(pdf.widgets[key] is widget for key, widget in widgets.items())
    assert _states(pdf) == states
    assert pdf.read() == signed_form
    assert (pdf.title, pdf.on_open_javascript) == (title, script)
    assert pdf.fonts == PdfWrapper(signed_form).fonts


@pytest.mark.parametrize(("key", "name", "value"), WIDGET_EDITS)
def test_signed_pdf_widget_rejects_changes(signed_form, key, name, value):
    # a widget kept from before rejects a property with a hook, or a value,
    # whatever it is, and nothing is queued
    pdf = PdfWrapper(signed_form)
    widget = pdf.widgets[key]
    states = _states(pdf)
    if value == "current":
        value = getattr(widget, name)

    with pytest.raises(InvalidOperationError) as error:
        setattr(widget, name, value)

    label = f"{type(widget).__name__} field '{key}' property '{name}'"
    _assert_signed_error(error.value, f"{label} cannot be changed")
    assert widget.hooks_to_trigger == []
    assert _states(pdf) == states
    assert pdf.read() == signed_form


@pytest.mark.parametrize("name", ["x", "y", "width", "height"])
def test_signed_pdf_radio_geometry_stays(signed_form, name):
    # a radio group's geometry is read as a copy, so changing it in place,
    # before an assignment that is rejected or without one, keeps the group
    # as the PDF has it
    pdf = PdfWrapper(signed_form)
    radio = pdf.widgets["radio_1"]
    before = getattr(radio, name)
    states = _states(pdf)

    values = getattr(radio, name)
    values += [100]  # what radio.x += [100] does before it assigns
    with pytest.raises(InvalidOperationError):
        setattr(radio, name, values)
    getattr(radio, name)[0] = 999

    assert len(before) == radio.number_of_options > 1
    assert getattr(radio, name) == before
    assert getattr(PdfWrapper(signed_form).widgets["radio_1"], name) == before
    assert _states(pdf) == states
    assert pdf.read() == signed_form


def test_signed_pdf_widget_keeps_settings(signed_form):
    # None puts back the value the PDF holds, and local settings, such as
    # preserve_aspect_ratio, don't change the PDF
    pdf = PdfWrapper(signed_form)
    for widget in pdf.widgets.values():
        widget.value = None
    pdf.widgets["signature"].preserve_aspect_ratio = False

    assert pdf.data == PdfWrapper(signed_form).data
    assert pdf.widgets["signature"].preserve_aspect_ratio is False
    assert all(not widget.hooks_to_trigger for widget in pdf.widgets.values())
    assert pdf.read() == signed_form


def test_signed_pdf_rejects_title_when_opened(signed_form):
    # a title of None leaves the PDF's
    with pytest.raises(InvalidOperationError) as error:
        PdfWrapper(signed_form, title="new")

    _assert_signed_error(error.value, "Cannot set the title")
    assert PdfWrapper(signed_form, title=None).read() == signed_form


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(copy.copy, id="copy"),
        pytest.param(copy.deepcopy, id="deepcopy"),
        pytest.param(lambda pdf: pickle.loads(pickle.dumps(pdf)), id="pickle"),
    ],
)
def test_signed_pdf_copies_keep_protection(signed_form, make):
    pdf = PdfWrapper(signed_form, generate_appearance_streams=True)
    pdf.read()

    result = make(pdf)

    assert result.read() == signed_form
    with pytest.raises(InvalidOperationError):
        result.fill({})
    with pytest.raises(InvalidOperationError):
        result.widgets["test_1"].readonly = True
    with pytest.raises(InvalidOperationError):
        result.pages[0]
    assert pdf.read() == signed_form


def test_signed_pdf_one_item_slice_is_itself(signed_form):
    pdf = PdfWrapper(signed_form)

    assert PdfArray([pdf])[0:1] is pdf
    assert PdfArray([pdf])[:] is pdf


@pytest.mark.parametrize(
    "take",
    [
        pytest.param(lambda pages: pages[0], id="index"),
        pytest.param(lambda pages: pages[-1], id="negative-index"),
        pytest.param(lambda pages: pages[0:1], id="one-page-slice"),
        pytest.param(lambda pages: next(iter(pages)), id="iterate"),
        pytest.param(lambda pages: next(reversed(pages)), id="reversed"),
        pytest.param(list, id="list"),
    ],
)
def test_signed_pdf_rejects_pages(signed_form, take):
    # the list counts the pages, but each is a new PDF; taking one again
    # raises again
    pdf = PdfWrapper(signed_form)
    pages = pdf.pages

    assert len(pages) == 1
    for _ in range(2):
        with pytest.raises(InvalidOperationError) as error:
            take(pages)
        _assert_signed_error(error.value, "Cannot extract page 1")
    assert pdf.read() == signed_form


def test_signed_pdf_subclass_rejects_pages(signed_form):
    # a subclass builds every page when it gets the list
    class Subclass(PdfWrapper):
        pass

    pdf = Subclass(signed_form)

    with pytest.raises(InvalidOperationError) as error:
        pdf.pages  # noqa: B018

    _assert_signed_error(error.value, "Cannot extract page 1")
    assert pdf.read() == signed_form


@pytest.mark.parametrize(
    ("merge", "index"),
    [
        pytest.param(lambda signed, _: PdfArray([signed]).merge(), 0, id="alone"),
        pytest.param(
            lambda signed, other: PdfArray([other, signed]).merge(), 1, id="second"
        ),
        pytest.param(
            lambda signed, other: PdfArray([signed, other]).merge(
                fail_on_duplicate_names=True
            ),
            0,
            id="fail-on-duplicate-names",
        ),
        pytest.param(
            lambda signed, other: PdfArray([other, signed])[0:2], 1, id="slice"
        ),
        pytest.param(
            lambda signed, other: PdfArray([other, other, signed])[1:],
            1,
            id="slice-from-1",
        ),
    ],
)
def test_signed_pdf_rejects_merging(signed_form, template_stream, merge, index):
    # even alone, since the result is a new PDF; the other wrappers keep
    # their queued changes
    signed = PdfWrapper(signed_form)
    other = PdfWrapper(template_stream)
    other.widgets["test"].font_size = 20
    queued = list(other.widgets["test"].hooks_to_trigger)

    with pytest.raises(InvalidOperationError) as error:
        merge(signed, other)

    _assert_signed_error(error.value, f"Cannot merge PdfArray item {index}")
    assert other.widgets["test"].hooks_to_trigger == queued
    assert signed.read() == signed_form
    assert PdfWrapper(other.read()).widgets["test"].font_size == 20


def test_signed_pdf_merge_checks_items_first(signed_form):
    # an item that isn't a wrapper is an invalid input
    with pytest.raises(InvalidInputError):
        PdfArray([PdfWrapper(signed_form), "not a wrapper"]).merge()


def test_signed_pdf_write_rejects_changed_read(signed_form, tmp_path):
    # nothing is written, and the signed PDF can still be written, also by a
    # read() that gives other bytes that are equal
    class Changed(PdfWrapper):
        def read(self):
            return super().read() + b"\n"

    class Equal(PdfWrapper):
        def read(self):
            return bytes(bytearray(super().read()))

    pdf = Changed(signed_form)
    path = tmp_path / "output.pdf"
    existing = tmp_path / "existing.pdf"
    existing.write_bytes(b"old")
    stream = BytesIO()

    for dest in (path, existing, stream):
        with pytest.raises(InvalidOperationError) as error:
            pdf.write(dest)
        _assert_signed_error(
            error.value, "Cannot write bytes from read() that differ from the PDF's"
        )

    assert not path.exists()
    assert existing.read_bytes() == b"old"
    assert stream.getvalue() == b""
    assert PdfWrapper.read(pdf) == signed_form
    Equal(signed_form).write(path)
    assert path.read_bytes() == signed_form


@pytest.mark.parametrize(
    ("failure", "cause"),
    [("write", type(None)), ("close", OSError), ("replace", OSError)],
)
def test_signed_pdf_write_failure_keeps_bytes(
    signed_form, tmp_path, monkeypatch, failure, cause
):
    # a failed write leaves the destination, and the next write succeeds; an
    # incomplete write has no other error as its cause
    pdf = PdfWrapper(signed_form)
    path = tmp_path / "output.pdf"
    path.write_bytes(b"old")

    with monkeypatch.context() as patched:
        inject_write_failure(patched, failure)
        with pytest.raises(OutputError) as error:
            pdf.write(path)

    assert_error_category(error.value, OutputError, OSError)
    assert isinstance(error.value.__cause__, cause)
    assert path.read_bytes() == b"old"
    pdf.write(path)
    assert path.read_bytes() == signed_form


def test_signed_pdf_short_stream_write(signed_form):
    # a stream that writes part of the PDF raises, and a retry writes it all
    class Short(BytesIO):
        def write(self, content):
            return super().write(content[:10])

    pdf = PdfWrapper(signed_form)

    with pytest.raises(OutputError):
        pdf.write(Short())

    stream = BytesIO()
    pdf.write(stream)
    assert stream.getvalue() == signed_form


def test_signed_pdf_error_categories(signed_form, tmp_path):
    # options of the wrong type are still invalid inputs, and a damaged
    # signed PDF is an unsupported feature
    for call in (
        lambda: PdfWrapper(signed_form, foo=True),  # pyright: ignore[reportCallIssue]
        lambda: PdfWrapper(signed_form, need_appearances="no"),
        lambda: setattr(PdfWrapper(signed_form), "need_appearances", "no"),
        lambda: PdfWrapper(signed_form).write(5),
    ):
        with pytest.raises(InvalidInputError):
            call()
    with pytest.raises(UnsupportedFeatureError):
        PdfWrapper(signed_form[: len(signed_form) // 2])
    with pytest.raises(OutputError):
        PdfWrapper(signed_form).write(tmp_path)
