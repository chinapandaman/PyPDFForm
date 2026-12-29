import copy
import os
import pickle
from io import BytesIO, StringIO

import pytest
from pikepdf import Array, Dictionary, Name, Stream, String

from PyPDFForm import (
    BlankPage,
    DigitalSignature,
    Fields,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfArray,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm._lib.backends.pypdf import byte_range
from tests.support.builders import (
    edit_pdf,
    get_field,
    get_fingerprint,
    make_digital_id,
    make_signer,
    with_encryption,
    with_field_entry,
    with_form_entry,
    with_signature_field,
)
from tests.support.checks import (
    assert_error_category,
    assert_hides_secrets,
    assert_ready_to_sign,
    assert_signature_widget,
    assert_signed_field,
)

PASSWORD = "pässwörd-2389"
CANNOT_PARSE = (
    "Cannot parse the digital ID for signature field '{key}' as PKCS#12. "
    "To draw an image, enable `draw_on_page`."
)


@pytest.mark.parametrize(
    "image", ["sample_signature.png", "sample_png_image.png", "sample_image.jpg"]
)
@pytest.mark.parametrize("key", ["signature", "applicant.signature"])
def test_reject_image_as_digital_id(image_samples, image, key):
    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(os.path.join(image_samples, image)).load(key)

    assert str(error.value) == CANNOT_PARSE.format(key=key)
    assert_error_category(error.value, InvalidInputError, ValueError)
    assert type(error.value.__cause__) is ValueError


@pytest.mark.parametrize(
    "password", [PASSWORD, PASSWORD.encode(), None], ids=["text", "bytes", "none"]
)
def test_digital_signature_hides_secrets(tmp_path, password):
    path = tmp_path / "secret-signer.p12"
    obj = DigitalSignature(path, password=password)

    assert repr(obj) == "DigitalSignature(<redacted>)"
    assert str(obj) == "DigitalSignature(<redacted>)"
    assert not hasattr(obj, "__dict__")


@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_digital_signature_rejects_pickling(protocol):
    obj = DigitalSignature(b"data", password=PASSWORD)

    with pytest.raises(InvalidInputError) as error:
        pickle.dumps({"signature": obj}, protocol=protocol)

    assert str(error.value) == (
        "A DigitalSignature can't be pickled, since it holds a digital ID and "
        "its password."
    )
    assert_error_category(error.value, InvalidInputError, TypeError)
    assert_hides_secrets(error.value, PASSWORD, b"data")


def test_digital_signature_copies_are_itself():
    obj = DigitalSignature(b"data", password=PASSWORD)

    assert copy.copy(obj) is obj
    assert copy.deepcopy({"signature": obj})["signature"] is obj


@pytest.mark.parametrize(
    ("arguments", "builtin", "message"),
    [
        (
            {"source": 1},
            TypeError,
            (
                "DigitalSignature argument 'source' must be bytes, a file path, or a "
                "readable file object, not int."
            ),
        ),
        (
            {"source": b"data", "password": 1},
            TypeError,
            (
                "DigitalSignature argument 'password' must be text, bytes or None, "
                "not int."
            ),
        ),
        (
            {"source": b"data", "password": bytearray(b"secret")},
            TypeError,
            (
                "DigitalSignature argument 'password' must be text, bytes or None, "
                "not bytearray."
            ),
        ),
        (
            {"source": b"data", "password": "secret-\ud800"},
            ValueError,
            "DigitalSignature argument 'password' can't be encoded as UTF-8.",
        ),
    ],
    ids=["source", "password", "password-bytearray", "password-surrogate"],
)
def test_reject_digital_signature(arguments, builtin, message):
    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(**arguments)

    assert str(error.value) == message
    assert_error_category(error.value, InvalidInputError, builtin)
    # the encoding error, which holds the password, isn't kept
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert_hides_secrets(error.value, "secret")


def test_reject_missing_digital_id(tmp_path):
    path = tmp_path / "missing.p12"

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(path, password=PASSWORD).load("signature")

    assert str(error.value).startswith("Signature field 'signature': [Errno 2]")
    assert isinstance(error.value, FileNotFoundError)
    assert isinstance(error.value.__cause__, FileNotFoundError)
    assert_hides_secrets(error.value, PASSWORD)


def test_reject_text_reader_digital_id():
    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(StringIO("text")).load("signature")

    assert str(error.value) == (
        "Signature field 'signature': the digital ID must give bytes when read, "
        "not str."
    )
    assert_error_category(error.value, InvalidInputError, TypeError)


# Signing in a fill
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


def _identity(name="Jane Roe", password=None):
    # the PKCS#12 data of make_signer's key and certificate for this name
    return make_digital_id(*make_signer(name), password=password)


def _form(*fields, **options):
    # a blank page with a signature field "signature" and these fields
    return PdfWrapper(BlankPage(), **options).bulk_create_fields(
        [Fields.SignatureField("signature", 1, 300, 30, width=200, height=50), *fields]
    )


def _assert_unchanged(pdf, stream, widgets, data):
    # the wrapper has the PDF, the widget objects and the values it had
    assert pdf.read() == stream
    assert pdf.widgets == widgets
    assert all(pdf.widgets[key] is widget for key, widget in widgets.items())
    assert pdf.data == data


@pytest.mark.parametrize("source", ["signature", "bytes", "path", "pathlike", "reader"])
def test_fill_signs_signature_field(sample_template_with_signature, tmp_path, source):
    data = _identity()
    path = tmp_path / "signer.p12"
    path.write_bytes(data)
    value = {
        "signature": DigitalSignature(data),
        "bytes": data,
        "path": str(path),
        "pathlike": path,
        "reader": BytesIO(data),
    }[source]
    pdf = PdfWrapper(sample_template_with_signature)
    widget = pdf.widgets["signature"]

    assert pdf.fill({"signature": value}) is pdf

    stream = pdf.read()
    assert_signature_widget(stream, sample_template_with_signature, "signature")
    assert_signed_field(stream, "signature", get_fingerprint("Jane Roe"))
    # the widget is the same object, which holds no value, as in the PDF
    assert pdf.widgets["signature"] is widget
    assert widget.value is None
    assert pdf.data == {"signature": None}
    # the PDF is final: writing it and opening it again keep its bytes
    output = tmp_path / "output.pdf"
    pdf.write(output)
    assert output.read_bytes() == stream
    assert PdfWrapper(stream).read() == stream
    with pytest.raises(InvalidOperationError):
        pdf.fill({})


def test_fill_signs_with_password(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)

    pdf.fill(
        {
            "signature": DigitalSignature(
                _identity(password=b"secret"), password="secret"
            )
        }
    )

    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_fill_and_sign_in_one_call():
    pdf = _form(
        Fields.TextField("name", 1, 100, 600),
        Fields.CheckBoxField("agree", 1, 100, 500),
        Fields.DropdownField("city", 1, 100, 400, options=["Paris", "Rome"]),
        generate_appearance_streams=True,
    )

    pdf.fill(
        {
            "name": "Jane Roe",
            "agree": True,
            "city": 1,
            "signature": DigitalSignature(_identity()),
        }
    )

    stream = pdf.read()
    # the values are in what the signature covers, with appearance streams
    assert_signed_field(stream, "signature", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(stream)
    assert PdfWrapper(stream).data == {
        "name": "Jane Roe",
        "agree": True,
        "city": 1,
        "signature": None,
    }
    assert pdf.data == PdfWrapper(stream).data


def test_fill_draws_one_signature_and_signs_another(
    sample_template_with_full_key, image_samples
):
    pdf = PdfWrapper(sample_template_with_full_key)
    pdf.widgets["Signature19"].draw_on_page = True

    pdf.fill(
        {
            "Signature17": DigitalSignature(_identity()),
            "Signature19": os.path.join(image_samples, "sample_signature.png"),
        }
    )

    stream = pdf.read()
    assert_signed_field(stream, "Signature17", get_fingerprint("Jane Roe"))
    # the drawing removed its field, before signing
    assert "Signature19" not in pdf.widgets
    assert "Signature19" not in PdfWrapper(stream).widgets


def test_fill_readonly_signs_and_locks_fields():
    pdf = _form(Fields.TextField("name", 1, 100, 600), generate_appearance_streams=True)

    pdf.fill(
        {"name": "Jane Roe", "signature": DigitalSignature(_identity())}, readonly=True
    )

    stream = pdf.read()
    assert_signed_field(stream, "signature", get_fingerprint("Jane Roe"))
    reopened = PdfWrapper(stream)
    assert reopened.widgets["name"].readonly is True
    assert reopened.widgets["signature"].readonly is True
    assert pdf.widgets["signature"].readonly is True


def test_fill_signs_created_field():
    pdf = _form()

    pdf.fill({"signature": DigitalSignature(_identity())})

    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_fill_signs_with_full_names(sample_template_with_full_key):
    pdf = PdfWrapper(sample_template_with_full_key, use_full_widget_name=True)
    (key,) = [
        key for key in pdf.widgets if key is not None and key.endswith("Signature17")
    ]

    pdf.fill({key: DigitalSignature(_identity())})

    assert_signed_field(pdf.read(), key, get_fingerprint("Jane Roe"))


def test_none_leaves_signature_field_unsigned(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)

    pdf.fill({"signature": None})

    assert pdf.read() == PdfWrapper(sample_template_with_signature).read()
    pdf.fill({"signature": DigitalSignature(_identity())})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


# What a fill can sign
def test_reject_two_digital_ids(sample_template_with_full_key):
    pdf = PdfWrapper(sample_template_with_full_key)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill(
            {
                "Nom Prénom P5": "Jane Roe",
                "Signature17": DigitalSignature(_identity()),
                "Signature19": _identity("John Doe"),
            }
        )

    assert str(error.value) == (
        "Cannot sign signature fields 'Signature17', 'Signature19' in one fill: "
        "PyPDFForm signs only one signature field of a PDF."
    )
    assert_error_category(error.value, InvalidOperationError, NotImplementedError)
    _assert_unchanged(pdf, *before)


def test_reject_digital_id_for_missing_key(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)

    with pytest.raises(InvalidInputError) as error:
        pdf.fill({"missing": DigitalSignature(_identity())})

    assert str(error.value) == (
        "Cannot sign signature field 'missing': the PDF has no field with this key."
    )
    assert_error_category(error.value, InvalidInputError, ValueError)


@pytest.mark.parametrize(
    ("template", "key", "message"),
    [
        (
            "sample_template.pdf",
            "test",
            (
                "Text field 'test' value can't be a DigitalSignature, since only "
                "signature fields sign with a digital ID."
            ),
        ),
        (
            "sample_template_with_image_field.pdf",
            "image_1",
            (
                "Image field 'image_1' value can't be a DigitalSignature, since only "
                "signature fields sign with a digital ID."
            ),
        ),
        (
            os.path.join("signature", "sample_template_with_signature.pdf"),
            "signature",
            (
                "Signature field 'signature' draws an image, since its `draw_on_page` "
                "is True, so its value can't be a DigitalSignature. To sign it, "
                "disable `draw_on_page`."
            ),
        ),
    ],
    ids=["text", "image", "drawing-signature"],
)
def test_reject_digital_id_for_other_field(pdf_samples, template, key, message):
    pdf = PdfWrapper(os.path.join(pdf_samples, template))
    if key == "signature":
        pdf.widgets[key].draw_on_page = True
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidInputError) as error:
        pdf.fill({key: DigitalSignature(_identity())})

    assert str(error.value) == message
    assert_error_category(error.value, InvalidInputError, TypeError)
    _assert_unchanged(pdf, *before)


def test_reject_value_of_signing_field(sample_template_with_signature, image_samples):
    pdf = PdfWrapper(sample_template_with_signature)
    widget = pdf.widgets["signature"]

    with pytest.raises(InvalidOperationError) as error:
        widget.value = os.path.join(image_samples, "sample_signature.png")

    assert str(error.value) == (
        "Signature field 'signature' signs with a digital ID, which fill() takes, "
        "so its value can't be set. To draw an image, enable `draw_on_page`."
    )
    assert_error_category(error.value, InvalidOperationError, ValueError)
    assert widget.value is None
    # None is allowed, and so is a value once the field draws
    widget.value = None
    widget.draw_on_page = True
    widget.value = os.path.join(image_samples, "sample_signature.png")


def test_draw_on_page_needs_value_cleared(
    sample_template_with_signature, image_samples
):
    pdf = PdfWrapper(sample_template_with_signature)
    widget = pdf.widgets["signature"]
    widget.draw_on_page = True
    widget.value = os.path.join(image_samples, "sample_signature.png")

    with pytest.raises(InvalidOperationError) as error:
        widget.draw_on_page = False

    assert str(error.value) == (
        "Signature field 'signature' has an image to draw, so `draw_on_page` "
        "can't change. Set `value` to None first."
    )
    assert widget.draw_on_page is True
    # setting it to what it is changes nothing, so it is allowed
    widget.draw_on_page = True
    widget.value = None
    widget.draw_on_page = False
    assert widget.signs_digitally is True


def test_draw_on_page_rejects_non_boolean(sample_template_with_signature):
    widget = PdfWrapper(sample_template_with_signature).widgets["signature"]

    with pytest.raises(InvalidInputError):
        widget.draw_on_page = 1

    assert widget.draw_on_page is False


def test_sample_value_names_digital_id(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)

    assert pdf.sample_data == {
        "signature": os.path.expanduser("~/Downloads/sample_digital_id.p12")
    }
    pdf.widgets["signature"].draw_on_page = True
    assert pdf.sample_data == {
        "signature": os.path.expanduser("~/Downloads/sample_image.jpg")
    }


def test_reject_unsignable_field_before_filling(sample_template_with_signature):
    # the field is read-only, which check_signable finds before anything
    # changes
    template = with_field_entry(sample_template_with_signature, "signature", "/Ff", 1)
    pdf = PdfWrapper(template)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"signature": DigitalSignature(_identity())}, readonly=True)

    assert str(error.value).startswith(SUBJECT.format(key="signature"))
    _assert_unchanged(pdf, *before)


def test_reject_encrypted_pdf(sample_template_with_signature):
    pdf = PdfWrapper(with_encryption(sample_template_with_signature))
    widgets, data = pdf.widgets.copy(), pdf.data

    with pytest.raises(UnsupportedFeatureError) as error:
        pdf.fill({"signature": DigitalSignature(_identity())})

    assert str(error.value) == (
        "Cannot sign signature field 'signature': the PDF is encrypted."
    )
    assert_error_category(error.value, UnsupportedFeatureError, ValueError)
    # each output is encrypted again, so its bytes differ
    assert pdf.widgets == widgets
    assert PdfWrapper(pdf.read()).data == data


def test_reject_unnamed_signature_field(sample_template_with_signature):
    template = edit_pdf(
        sample_template_with_signature,
        lambda pdf: get_field(pdf, "signature").__delitem__("/T"),
    )
    pdf = PdfWrapper(template)
    assert list(pdf.widgets) == [None]

    with pytest.raises(UnsupportedFeatureError) as error:
        pdf.fill({None: DigitalSignature(_identity())})

    assert str(error.value) == (
        "Cannot sign a signature field without a name by its short name. Open "
        "the PDF with use_full_widget_name=True to sign it by its full name."
    )
    # its full name is "", which signs it, and the signed PDF is final
    pdf = PdfWrapper(template, use_full_widget_name=True)
    pdf.fill({"": DigitalSignature(_identity())})
    with pytest.raises(InvalidOperationError, match="the PDF is signed"):
        PdfWrapper(pdf.read()).fill({})


# Failing late
class _OneWayReader:
    # a binary file object that can't be moved back, such as a pipe
    def __init__(self, data):
        super().__init__()
        self._data = BytesIO(data)

    def read(self, *args):
        return self._data.read(*args)

    def tell(self):
        raise OSError

    def seek(self, *args):
        raise OSError


def test_late_failure_restores_wrapper(image_samples):
    pdf = _form(
        Fields.TextField("name", 1, 100, 600),
        Fields.SignatureField("drawn", 1, 100, 300, width=100, height=40),
    )
    pdf.widgets["drawn"].draw_on_page = True
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill(
            {
                "name": "Jane Roe",
                "drawn": os.path.join(image_samples, "sample_signature.png"),
                "signature": DigitalSignature(_identity()),
            },
            readonly=True,
        )

    assert str(error.value) == (
        DRAWN_BY_VIEWERS.format(
            subject=SUBJECT.format(key="signature"), name="name", page=1
        )
        + f" {GENERATE}"
    )
    assert_error_category(error.value, InvalidOperationError, ValueError)
    # the value, the drawing and the read-only flags are undone
    _assert_unchanged(pdf, *before)
    assert pdf.widgets["name"].readonly is not True
    # a fill without the value signs
    pdf.fill({"signature": DigitalSignature(_identity())})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


class _InterruptedOnce(BytesIO):
    # a binary file object whose first read stops partway, as when Ctrl+C
    # interrupts it
    interrupted = False

    def read(self, *args):
        if self.interrupted:
            return super().read(*args)
        self.interrupted = True
        super().read(10)
        raise KeyboardInterrupt


def test_interrupted_fill_restores_wrapper(image_samples):
    # a caller that handles the interruption keeps the wrapper as it was,
    # and the file objects where they were, so it can fill again
    pdf = _form(
        Fields.TextField("name", 1, 100, 600),
        Fields.SignatureField("drawn", 1, 100, 300, width=100, height=40),
        generate_appearance_streams=True,
    )
    pdf.widgets["drawn"].draw_on_page = True
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    with open(os.path.join(image_samples, "sample_signature.png"), "rb") as f:
        image = BytesIO(f.read())
    reader = _InterruptedOnce(b"prefix" + _identity())
    reader.seek(len(b"prefix"))
    values = {"name": "Jane Roe", "drawn": image, "signature": DigitalSignature(reader)}

    with pytest.raises(KeyboardInterrupt):
        pdf.fill(values, readonly=True)

    assert reader.interrupted
    assert reader.tell() == len(b"prefix")
    assert image.tell() == 0
    _assert_unchanged(pdf, *before)
    assert not any(widget.readonly for widget in pdf.widgets.values())
    pdf.fill(values, readonly=True)
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_check_failure_leaves_reader_unread():
    # the appearance check fails before the ID is read
    pdf = _form(Fields.TextField("name", 1, 100, 600))
    identity = DigitalSignature(_OneWayReader(_identity()))

    with pytest.raises(InvalidOperationError):
        pdf.fill({"name": "Jane Roe", "signature": identity})

    pdf.fill({"signature": identity})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_late_failure_moves_reader_back(monkeypatch):
    # writing the signed PDF fails after the ID is read, as when the PDF is
    # too large for its /ByteRange
    pdf = _form(Fields.TextField("name", 1, 100, 600), generate_appearance_streams=True)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    reader = BytesIO(b"prefix" + _identity())
    reader.seek(len(b"prefix"))
    identity = DigitalSignature(reader)
    monkeypatch.setattr(byte_range, "_DIGITS", 3)

    with pytest.raises(OutputError):
        pdf.fill({"name": "Jane Roe", "signature": identity})

    assert reader.tell() == len(b"prefix")
    _assert_unchanged(pdf, *before)
    # the same DigitalSignature signs once the fill can
    monkeypatch.undo()
    pdf.fill({"name": "Jane Roe", "signature": identity})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_late_failure_consumes_one_way_reader(monkeypatch):
    pdf = _form()
    identity = DigitalSignature(_OneWayReader(_identity()))
    monkeypatch.setattr(byte_range, "_DIGITS", 3)

    with pytest.raises(OutputError):
        pdf.fill({"signature": identity})

    # the ID was read and can't be read again, so it must be given again
    monkeypatch.undo()
    with pytest.raises(InvalidInputError) as error:
        pdf.fill({"signature": identity})
    assert str(error.value) == (
        "Signature field 'signature': the digital ID was read from a file object "
        "that can't be moved back, by a fill that failed. Give the ID again in a "
        "new DigitalSignature."
    )
    assert_error_category(error.value, InvalidInputError, ValueError)
    pdf.fill({"signature": DigitalSignature(_OneWayReader(_identity()))})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_unreadable_id_restores_wrapper(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidInputError) as error:
        pdf.fill({"signature": b"not an ID"})

    assert str(error.value) == CANNOT_PARSE.format(key="signature")
    _assert_unchanged(pdf, *before)


def test_digital_id_read_once(monkeypatch, sample_template_with_signature):
    reads = []
    original = DigitalSignature.load

    def load(self, key):
        reads.append(key)
        return original(self, key)

    monkeypatch.setattr(DigitalSignature, "load", load)

    PdfWrapper(sample_template_with_signature).fill(
        {"signature": DigitalSignature(_identity())}
    )

    assert reads == ["signature"]


# Appearance streams for signing
def test_reject_value_without_appearance():
    pdf = _form(Fields.TextField("name", 1, 100, 600))

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"name": "Jane Roe", "signature": DigitalSignature(_identity())})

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
                "signature": DigitalSignature(_identity()),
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
    pdf = _form(need_appearances=need_appearances)
    if not need_appearances:
        pdf = PdfWrapper(
            with_form_entry(pdf.read(), "/NeedAppearances", True),
        )

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"signature": DigitalSignature(_identity())})

    assert str(error.value) == (
        ASKS_VIEWERS.format(subject=SUBJECT.format(key="signature")) + f" {GENERATE}"
    )


def test_need_appearances_false_signs():
    pdf = PdfWrapper(with_form_entry(_form().read(), "/NeedAppearances", False))

    pdf.fill({"signature": DigitalSignature(_identity())})

    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_generated_mode_signs_template_that_asks_viewers():
    template = with_form_entry(_form().read(), "/NeedAppearances", True)
    pdf = PdfWrapper(template, generate_appearance_streams=True)

    pdf.fill({"signature": DigitalSignature(_identity())})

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
        PdfWrapper(prefilled).fill({"signature": DigitalSignature(_identity())})
    assert "'test' on page 1" in str(error.value)

    pdf = PdfWrapper(prefilled, generate_appearance_streams=True)
    pdf.fill({"signature": DigitalSignature(_identity())})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(pdf.read())
    assert PdfWrapper(pdf.read()).data["test"] == "Jane Roe"


def test_style_change_needs_generated_mode():
    # a style change removes the appearance stream of a field with a value
    prefilled = (
        _form(Fields.TextField("name", 1, 100, 600), generate_appearance_streams=True)
        .fill({"name": "Jane Roe"})
        .read()
    )
    pdf = PdfWrapper(prefilled)
    pdf.widgets["name"].font_size = 20

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"signature": DigitalSignature(_identity())})

    assert "'name' on page 1" in str(error.value)


def test_generated_mode_rejects_field_it_cannot_draw():
    # the generator leaves comb fields to the viewer
    pdf = _form(
        Fields.TextField("code", 1, 100, 600, max_length=4, comb=True),
        generate_appearance_streams=True,
    )
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"code": "1234", "signature": DigitalSignature(_identity())})

    assert str(error.value) == (
        DRAWN_BY_VIEWERS.format(
            subject=SUBJECT.format(key="signature"), name="code", page=1
        )
        + f" {NOT_GENERATED}"
    )
    _assert_unchanged(pdf, *before)


def test_empty_values_need_no_appearance():
    # an empty text field and a dropdown with nothing selected show nothing
    pdf = _form(
        Fields.TextField("name", 1, 100, 600),
        Fields.DropdownField("city", 1, 100, 400, options=["Paris", "Rome"]),
    )

    pdf.fill({"signature": DigitalSignature(_identity())})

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
        pdf.fill({"signature": DigitalSignature(_identity())})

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
            pdf.fill({"signature": DigitalSignature(_identity())})
        assert str(error.value) == (
            DRAWN_BY_VIEWERS.format(
                subject=SUBJECT.format(key="signature"), name="test", page=1
            )
            + f" {GENERATE}"
        )
    else:
        pdf.fill({"signature": DigitalSignature(_identity())})
        assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))
