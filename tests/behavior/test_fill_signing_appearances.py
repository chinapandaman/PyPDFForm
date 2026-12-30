import pytest
from pikepdf import Array, Dictionary, Name, Stream, String

from PyPDFForm import (
    BlankPage,
    DigitalSignature,
    Fields,
    InvalidOperationError,
    PdfArray,
    PdfWrapper,
)
from tests.support.builders import (
    build_signature_form,
    edit_pdf,
    get_field,
    get_fingerprint,
    make_signer_id,
    with_form_entry,
    with_signature_field,
)
from tests.support.checks import (
    assert_ready_to_sign,
    assert_signed_field,
    assert_wrapper_unchanged,
)

SUBJECT = "Cannot sign signature field '{key}'"
GENERATE = "To sign it, open the PDF with generate_appearance_streams=True."
NOT_GENERATED = "PyPDFForm can't generate the appearance streams they need."
DRAWN_BY_VIEWERS = (
    "{subject}: field '{name}' on page {page} has a value but no appearance "
    "stream, so PDF viewers would draw it, and the signature wouldn't cover "
    "what they draw."
)
ASKS_VIEWERS = (
    "{subject}: the form asks PDF viewers to draw its fields (/NeedAppearances), "
    "and the signature wouldn't cover what they draw."
)


def test_reject_value_without_appearance():
    pdf = build_signature_form(Fields.TextField("name", 1, 100, 600))

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"name": "Jane Roe", "signature": DigitalSignature(make_signer_id())})

    assert isinstance(error.value, ValueError)
    assert str(error.value).endswith(GENERATE)


def test_reject_values_on_pages_named_once():
    # a field with two widgets on two pages, and another field, all filled
    pdf = PdfArray([PdfWrapper(BlankPage()), PdfWrapper(BlankPage())]).merge().pdf
    pdf = pdf.bulk_create_fields(
        [
            Fields.TextField("name", 1, 100, 600),
            Fields.TextField("name", 2, 100, 600),
            Fields.TextField("city", 1, 100, 500),
            Fields.SignatureField("signature", 1, 300, 30, width=200, height=50),
        ]
    )

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill(
            {
                "name": "Jane Roe",
                "city": "Paris",
                "signature": DigitalSignature(make_signer_id()),
            }
        )

    assert str(error.value) == (
        "Cannot sign signature field 'signature': fields 'name' on page 1, "
        "'city' on page 1, 'name' on page 2 have a value but no appearance "
        "stream, so PDF viewers would draw them, and the signature wouldn't "
        f"cover what they draw. {GENERATE}"
    )


@pytest.mark.parametrize("need_appearances", [False, True])
def test_reject_need_appearances(need_appearances):
    pdf = build_signature_form(need_appearances=need_appearances)
    if not need_appearances:
        pdf = PdfWrapper(
            with_form_entry(pdf.read(), "/NeedAppearances", True),
        )

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"signature": DigitalSignature(make_signer_id())})

    assert str(error.value) == (
        ASKS_VIEWERS.format(subject=SUBJECT.format(key="signature")) + f" {GENERATE}"
    )


def test_need_appearances_false_signs():
    pdf = PdfWrapper(
        with_form_entry(build_signature_form().read(), "/NeedAppearances", False)
    )

    pdf.fill({"signature": DigitalSignature(make_signer_id())})

    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_generated_mode_signs_template_that_asks_viewers():
    template = with_form_entry(build_signature_form().read(), "/NeedAppearances", True)
    pdf = PdfWrapper(template, generate_appearance_streams=True)

    pdf.fill({"signature": DigitalSignature(make_signer_id())})

    stream = pdf.read()
    assert_signed_field(stream, "signature", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(stream)


def test_prefilled_template_needs_generated_mode(template_stream):
    # a PDF filled by default has a value without an appearance stream; opened
    # again by default it can't be signed, and with generated mode it can
    prefilled = (
        PdfWrapper(with_signature_field(template_stream))
        .fill({"test": "Jane Roe"})
        .read()
    )

    with pytest.raises(InvalidOperationError) as error:
        PdfWrapper(prefilled).fill({"signature": DigitalSignature(make_signer_id())})
    assert "'test' on page 1" in str(error.value)

    pdf = PdfWrapper(prefilled, generate_appearance_streams=True)
    pdf.fill({"signature": DigitalSignature(make_signer_id())})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(pdf.read())
    assert PdfWrapper(pdf.read()).data["test"] == "Jane Roe"


def test_style_change_needs_generated_mode():
    # a style change removes the appearance stream of a field with a value
    prefilled = (
        build_signature_form(
            Fields.TextField("name", 1, 100, 600), generate_appearance_streams=True
        )
        .fill({"name": "Jane Roe"})
        .read()
    )
    pdf = PdfWrapper(prefilled)
    pdf.widgets["name"].font_size = 20

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"signature": DigitalSignature(make_signer_id())})

    assert "'name' on page 1" in str(error.value)


def test_generated_mode_rejects_field_it_cannot_draw():
    # the generator leaves comb fields to the viewer
    pdf = build_signature_form(
        Fields.TextField("code", 1, 100, 600, max_length=4, comb=True),
        generate_appearance_streams=True,
    )
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"code": "1234", "signature": DigitalSignature(make_signer_id())})

    assert str(error.value) == (
        DRAWN_BY_VIEWERS.format(
            subject=SUBJECT.format(key="signature"), name="code", page=1
        )
        + f" {NOT_GENERATED}"
    )
    assert_wrapper_unchanged(pdf, *before)


def test_empty_values_need_no_appearance():
    # an empty text field and a dropdown with nothing selected show nothing
    pdf = build_signature_form(
        Fields.TextField("name", 1, 100, 600),
        Fields.DropdownField("city", 1, 100, 400, options=["Paris", "Rome"]),
    )

    pdf.fill({"signature": DigitalSignature(make_signer_id())})

    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def _with_unnamed_widget(stream, holder):
    # the text field "test", which has no appearance stream, as a field whose
    # only widget is a kid without a name, with /V "a" on the field or on the
    # widget
    def change(pdf):
        widget = get_field(pdf, "test")
        fields = pdf.Root.AcroForm.Fields
        index = next(
            number for number, each in enumerate(fields) if each.objgen == widget.objgen
        )
        field = pdf.make_indirect(
            Dictionary(T=widget.T, FT=widget.FT, Kids=Array([widget]))
        )
        fields[index] = field
        for key in ("/T", "/FT", "/V"):
            if key in widget:
                del widget[key]
        widget.Parent = field
        (field if holder == "field" else widget).V = String("a")

    return edit_pdf(stream, change)


@pytest.mark.parametrize("holder", ["field", "widget"])
def test_value_of_unnamed_widget_needs_appearance(template_stream, holder):
    # a viewer shows the widget's own /V, or the one it inherits, even when
    # its field has none
    pdf = PdfWrapper(
        _with_unnamed_widget(with_signature_field(template_stream), holder)
    )

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"signature": DigitalSignature(make_signer_id())})

    assert str(error.value) == (
        DRAWN_BY_VIEWERS.format(
            subject=SUBJECT.format(key="signature"), name="test", page=1
        )
        + f" {GENERATE}"
    )


def _with_raw_value(stream, value):
    # the text field "test", which has no appearance stream, with this /V,
    # made in the PDF: a function of the PDF, for values such as streams
    def change(pdf):
        get_field(pdf, "test").V = value(pdf)

    return edit_pdf(stream, change)


@pytest.mark.parametrize(
    ("value", "drawn"),
    [
        (lambda pdf: String(""), False),
        (lambda pdf: String(b"\xfe\xff"), False),
        (lambda pdf: Array([String(""), String(b"\xfe\xff")]), False),
        (lambda pdf: Array([String(""), String("a")]), True),
        (lambda pdf: Stream(pdf, b""), False),
        (lambda pdf: Stream(pdf, b"a"), True),
        (lambda pdf: Name("/a"), True),
        (lambda pdf: String("a"), True),
    ],
    ids=[
        "empty",
        "byte-order-mark",
        "empty-array",
        "array",
        "empty-stream",
        "stream",
        "name",
        "text",
    ],
)
def test_value_without_appearance(template_stream, value, drawn):
    # a value that shows nothing needs no appearance stream, and any other
    # value, of whatever type, does
    template = _with_raw_value(with_signature_field(template_stream), value)
    pdf = PdfWrapper(template)

    if drawn:
        with pytest.raises(InvalidOperationError) as error:
            pdf.fill({"signature": DigitalSignature(make_signer_id())})
        assert str(error.value) == (
            DRAWN_BY_VIEWERS.format(
                subject=SUBJECT.format(key="signature"), name="test", page=1
            )
            + f" {GENERATE}"
        )
    else:
        pdf.fill({"signature": DigitalSignature(make_signer_id())})
        assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))
