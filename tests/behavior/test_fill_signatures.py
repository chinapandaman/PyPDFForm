import copy
import os
import pickle
from io import BytesIO, StringIO

import pytest

from PyPDFForm import (
    Annotations,
    DigitalSignature,
    Fields,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm._lib.backends.pypdf import byte_range
from tests.support.builders import (
    build_signature_form,
    edit_pdf,
    get_field,
    get_fingerprint,
    make_signer_id,
    with_encryption,
    with_field_entry,
)
from tests.support.checks import (
    assert_annotations_preserved,
    assert_drawn_images,
    assert_error_category,
    assert_hides_secrets,
    assert_image_button,
    assert_ready_to_sign,
    assert_signature_widget,
    assert_signed_field,
    assert_wrapper_unchanged,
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
DRAWN_BY_VIEWERS = (
    "{subject}: field '{name}' on page {page} has a value but no appearance "
    "stream, so PDF viewers would draw it, and the signature wouldn't cover "
    "what they draw."
)


@pytest.mark.parametrize("source", ["signature", "bytes", "path", "pathlike", "reader"])
def test_fill_signs_signature_field(sample_template_with_signature, tmp_path, source):
    data = make_signer_id()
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
                make_signer_id(password=b"secret"), password="secret"
            )
        }
    )

    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_fill_and_sign_in_one_call():
    pdf = build_signature_form(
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
            "signature": DigitalSignature(make_signer_id()),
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
            "Signature17": DigitalSignature(make_signer_id()),
            "Signature19": os.path.join(image_samples, "sample_signature.png"),
        }
    )

    stream = pdf.read()
    assert_signed_field(stream, "Signature17", get_fingerprint("Jane Roe"))
    # the drawing removed its field, before signing
    assert "Signature19" not in pdf.widgets
    assert "Signature19" not in PdfWrapper(stream).widgets


def test_fill_mixed_values_and_sign(image_samples):
    # one fill gives a text field a value, shows an image in one image field
    # and draws another, draws the image of one signature field, signs
    # another and leaves a field empty, and the annotations that aren't
    # widgets stay as they were; signing changes only the signature field of
    # the same fill without it, which draws as filling only the drawings does
    photo = os.path.join(image_samples, "sample_png_image.png")
    drawing = os.path.join(image_samples, "sample_signature.png")
    form = (
        build_signature_form(
            Fields.TextField("name", 1, 100, 650, width=200, height=30),
            Fields.TextField("note", 1, 100, 600, width=200, height=30),
            Fields.ImageField("photo", 1, 100, 400, width=300, height=150),
            Fields.ImageField("logo", 1, 100, 250, width=150, height=60),
            Fields.SignatureField("drawn", 1, 300, 250, width=150, height=60),
        )
        .annotate(
            [
                Annotations.TextAnnotation(1, 450, 700, contents="unrelated"),
                Annotations.LinkAnnotation(
                    1, 450, 650, 95, 20, uri="https://example.com/"
                ),
            ]
        )
        .read()
    )

    def prepared():
        # the form, with the logo and the drawn signature stretched on the page
        pdf = PdfWrapper(form, generate_appearance_streams=True)
        for key in ("logo", "drawn"):
            pdf.widgets[key].draw_on_page = True
        pdf.widgets["drawn"].preserve_aspect_ratio = False
        return pdf

    values = {"name": "Jane Roe", "photo": photo, "logo": drawing, "drawn": drawing}
    drawn = prepared().fill({"logo": drawing, "drawn": drawing}).read()
    unsigned = prepared().fill(values).read()
    pdf = prepared()

    pdf.fill({**values, "signature": DigitalSignature(make_signer_id())})

    stream = pdf.read()
    assert_signed_field(stream, "signature", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(stream)
    assert_signature_widget(stream, unsigned, "signature")
    # the photo two points inside the edges of its field, which has a border
    assert_image_button(unsigned, drawn, "photo", photo, (2, 2, 296, 146))
    assert_drawn_images(drawn, form, ["logo", "drawn"], drawing)
    assert_annotations_preserved(
        form, stream, ["name", "photo", "logo", "drawn", "signature"]
    )
    data = {"name": "Jane Roe", "note": "", "photo": None, "signature": None}
    assert pdf.data == PdfWrapper(stream).data == data


def test_fill_readonly_signs_and_locks_fields():
    pdf = build_signature_form(
        Fields.TextField("name", 1, 100, 600), generate_appearance_streams=True
    )

    pdf.fill(
        {"name": "Jane Roe", "signature": DigitalSignature(make_signer_id())},
        readonly=True,
    )

    stream = pdf.read()
    assert_signed_field(stream, "signature", get_fingerprint("Jane Roe"))
    reopened = PdfWrapper(stream)
    assert reopened.widgets["name"].readonly is True
    assert reopened.widgets["signature"].readonly is True
    assert pdf.widgets["signature"].readonly is True


def test_fill_signs_created_field():
    pdf = build_signature_form()

    pdf.fill({"signature": DigitalSignature(make_signer_id())})

    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_fill_signs_with_full_names(sample_template_with_full_key):
    pdf = PdfWrapper(sample_template_with_full_key, use_full_widget_name=True)
    (key,) = [
        key for key in pdf.widgets if key is not None and key.endswith("Signature17")
    ]

    pdf.fill({key: DigitalSignature(make_signer_id())})

    assert_signed_field(pdf.read(), key, get_fingerprint("Jane Roe"))


def test_none_leaves_signature_field_unsigned(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)

    pdf.fill({"signature": None})

    assert pdf.read() == PdfWrapper(sample_template_with_signature).read()
    pdf.fill({"signature": DigitalSignature(make_signer_id())})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


# What a fill can sign
def test_reject_digital_id_for_missing_key(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)

    with pytest.raises(InvalidInputError) as error:
        pdf.fill({"missing": DigitalSignature(make_signer_id())})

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
        pdf.fill({key: DigitalSignature(make_signer_id())})

    assert str(error.value) == message
    assert_error_category(error.value, InvalidInputError, TypeError)
    assert_wrapper_unchanged(pdf, *before)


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


@pytest.mark.parametrize(
    ("key", "shown"),
    [
        ("Review\nSignature", "'Review\\nSignature'"),
        ("Review\\nSignature", "'Review\\\\nSignature'"),
    ],
    ids=["line-break", "backslash"],
)
def test_errors_tell_look_alike_keys_apart(key, shown):
    # a key with a line break and one with a backslash and an "n" are written
    # differently, each on one line, whichever message names them
    form = build_signature_form(
        Fields.SignatureField("Review\nSignature", 1, 50, 100, width=200, height=50),
        Fields.SignatureField("Review\\nSignature", 1, 50, 200, width=200, height=50),
    ).read()
    pdf = PdfWrapper(form)

    with pytest.raises(InvalidInputError) as signing:
        pdf.fill({key: DigitalSignature(b"not a digital ID")})
    with pytest.raises(InvalidInputError) as setting:
        pdf.widgets[key].draw_on_page = "yes"

    assert str(signing.value) == CANNOT_PARSE.format(key=shown[1:-1])
    assert str(setting.value) == (
        f"Signature field {shown} property 'draw_on_page' must be True or False, "
        "not str."
    )


def test_sample_value_names_digital_id(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)

    assert pdf.sample_data == {
        "signature": os.path.expanduser("~/Downloads/sample_digital_id.p12")
    }
    pdf.widgets["signature"].draw_on_page = True
    assert pdf.sample_data == {
        "signature": os.path.expanduser("~/Downloads/sample_image.jpg")
    }


def test_signed_field_has_no_sample_after_fill(sample_template_with_full_key):
    # once fill() signs the field, it has no sample, as after reopening the
    # PDF; the other signature field keeps its sample
    pdf = PdfWrapper(sample_template_with_full_key)
    expected = pdf.sample_data
    del expected["Signature17"]

    pdf.fill({"Signature17": DigitalSignature(make_signer_id())})

    assert pdf.sample_data == expected
    assert PdfWrapper(pdf.read()).sample_data == expected
    assert expected["Signature19"] == os.path.expanduser(
        "~/Downloads/sample_digital_id.p12"
    )


def test_reject_unsignable_field_before_filling(sample_template_with_signature):
    # the field is read-only, which check_signable finds before anything
    # changes
    template = with_field_entry(sample_template_with_signature, "signature", "/Ff", 1)
    pdf = PdfWrapper(template)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill({"signature": DigitalSignature(make_signer_id())}, readonly=True)

    assert str(error.value).startswith(SUBJECT.format(key="signature"))
    assert_wrapper_unchanged(pdf, *before)


def test_reject_encrypted_pdf(sample_template_with_signature):
    pdf = PdfWrapper(with_encryption(sample_template_with_signature))
    widgets, data = pdf.widgets.copy(), pdf.data

    with pytest.raises(UnsupportedFeatureError) as error:
        pdf.fill({"signature": DigitalSignature(make_signer_id())})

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
        pdf.fill({None: DigitalSignature(make_signer_id())})

    assert str(error.value) == (
        "Cannot sign a signature field without a name by its short name. Open "
        "the PDF with use_full_widget_name=True to sign it by its full name."
    )
    # its full name is "", which signs it, and the signed PDF is final
    pdf = PdfWrapper(template, use_full_widget_name=True)
    pdf.fill({"": DigitalSignature(make_signer_id())})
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
    pdf = build_signature_form(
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
                "signature": DigitalSignature(make_signer_id()),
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
    assert_wrapper_unchanged(pdf, *before)
    assert pdf.widgets["name"].readonly is not True
    # a fill without the value signs
    pdf.fill({"signature": DigitalSignature(make_signer_id())})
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
    pdf = build_signature_form(
        Fields.TextField("name", 1, 100, 600),
        Fields.SignatureField("drawn", 1, 100, 300, width=100, height=40),
        generate_appearance_streams=True,
    )
    pdf.widgets["drawn"].draw_on_page = True
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    with open(os.path.join(image_samples, "sample_signature.png"), "rb") as f:
        image = BytesIO(f.read())
    reader = _InterruptedOnce(b"prefix" + make_signer_id())
    reader.seek(len(b"prefix"))
    values = {"name": "Jane Roe", "drawn": image, "signature": DigitalSignature(reader)}

    with pytest.raises(KeyboardInterrupt):
        pdf.fill(values, readonly=True)

    assert reader.interrupted
    assert reader.tell() == len(b"prefix")
    assert image.tell() == 0
    assert_wrapper_unchanged(pdf, *before)
    assert not any(widget.readonly for widget in pdf.widgets.values())
    pdf.fill(values, readonly=True)
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_check_failure_leaves_reader_unread():
    # the appearance check fails before the ID is read
    pdf = build_signature_form(Fields.TextField("name", 1, 100, 600))
    identity = DigitalSignature(_OneWayReader(make_signer_id()))

    with pytest.raises(InvalidOperationError):
        pdf.fill({"name": "Jane Roe", "signature": identity})

    pdf.fill({"signature": identity})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_late_failure_moves_reader_back(monkeypatch):
    # writing the signed PDF fails after the ID is read, as when the PDF is
    # too large for its /ByteRange
    pdf = build_signature_form(
        Fields.TextField("name", 1, 100, 600), generate_appearance_streams=True
    )
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    reader = BytesIO(b"prefix" + make_signer_id())
    reader.seek(len(b"prefix"))
    identity = DigitalSignature(reader)
    monkeypatch.setattr(byte_range, "_DIGITS", 3)

    with pytest.raises(OutputError):
        pdf.fill({"name": "Jane Roe", "signature": identity})

    assert reader.tell() == len(b"prefix")
    assert_wrapper_unchanged(pdf, *before)
    # the same DigitalSignature signs once the fill can
    monkeypatch.undo()
    pdf.fill({"name": "Jane Roe", "signature": identity})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_late_failure_consumes_one_way_reader(monkeypatch):
    pdf = build_signature_form()
    identity = DigitalSignature(_OneWayReader(make_signer_id()))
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
    pdf.fill({"signature": DigitalSignature(_OneWayReader(make_signer_id()))})
    assert_signed_field(pdf.read(), "signature", get_fingerprint("Jane Roe"))


def test_unreadable_id_restores_wrapper(sample_template_with_signature):
    pdf = PdfWrapper(sample_template_with_signature)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)

    with pytest.raises(InvalidInputError) as error:
        pdf.fill({"signature": b"not an ID"})

    assert str(error.value) == CANNOT_PARSE.format(key="signature")
    assert_wrapper_unchanged(pdf, *before)


def test_digital_id_read_once(monkeypatch, sample_template_with_signature):
    reads = []
    original = DigitalSignature.load

    def load(self, key):
        reads.append(key)
        return original(self, key)

    monkeypatch.setattr(DigitalSignature, "load", load)

    PdfWrapper(sample_template_with_signature).fill(
        {"signature": DigitalSignature(make_signer_id())}
    )

    assert reads == ["signature"]
