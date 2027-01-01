import copy
import os
import pickle
from collections.abc import ItemsView, Mapping
from io import BytesIO

import pytest
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from pypdf import PdfReader

from PyPDFForm import (
    DigitalSignature,
    Fields,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfWrapper,
    UnsupportedFeatureError,
)
from PyPDFForm._lib.backends.signing import DigitalId
from PyPDFForm._lib.core.cache import cache
from PyPDFForm._lib.core.errors import OutputOSError, UnsupportedFeatureValueError
from PyPDFForm._lib.operations import output, sign
from tests.support.builders import (
    build_signature_form,
    get_fingerprint,
    make_digital_id,
    make_signer,
    make_signer_id,
    under_parents,
)
from tests.support.checks import (
    assert_annotations_preserved,
    assert_drawn_image,
    assert_error_category,
    assert_forgotten,
    assert_hides_secrets,
    assert_image_button,
    assert_ready_to_sign,
    assert_signature_widget,
    assert_signed_revisions,
    assert_wrapper_unchanged,
    find_secrets,
    get_revisions,
    inject_write_failure,
    record_loads,
)

# the signer of each field
SIGNERS = {
    "Signature17": "John Doe",
    "Signature19": "Jane Roe",
    "signature": "Jane Roe",
    "second": "John Doe",
    "third": "Alex Poe",
    "signature.sign": "Jane Roe",
    "second.sign": "John Doe",
}
SIGNED = (
    "Cannot fill fields, since the PDF is signed and its signature covers its "
    "bytes as they are. Use an unsigned copy instead."
)
PAGE_5 = [["Signature17", "Signature19"], ["Signature19", "Signature17"]]


def _ids(order):
    # a DigitalSignature of each field's signer, in this order
    return {key: DigitalSignature(make_signer_id(SIGNERS[key])) for key in order}


def _signers(order):
    return [(key, get_fingerprint(SIGNERS[key])) for key in order]


class _Pairs(Mapping):
    # a mapping whose items give a key more than once, as a MultiDict's do;
    # looking a key up gives its first value
    def __init__(self, pairs):
        super().__init__()
        self.pairs = pairs

    def __getitem__(self, key):
        return next(value for each, value in self.pairs if each == key)

    def __iter__(self):
        return (key for key, _ in self.pairs)

    def __len__(self):
        return len(self.pairs)

    def items(self):
        return _PairsView(self)


class _PairsView(ItemsView):
    def __iter__(self):
        return iter(self._mapping.pairs)


# What a batch signs
@pytest.mark.parametrize("order", PAGE_5, ids=["17-19", "19-17"])
def test_fill_signs_page_5_in_given_order(
    sample_template_with_full_key, tmp_path, order
):
    # the example of #2395: each ID with its own password, signed in the
    # order of the mapping, whatever the order of the page
    passwords = {"Signature17": "john-pässwörd", "Signature19": "jane-pässwörd"}
    identities = {
        key: make_signer_id(SIGNERS[key], password=passwords[key].encode())
        for key in order
    }
    pdf = PdfWrapper(sample_template_with_full_key)

    pdf.fill(
        {
            key: DigitalSignature(identities[key], password=passwords[key])
            for key in order
        }
    ).write(tmp_path / "both.pdf")

    stream = (tmp_path / "both.pdf").read_bytes()
    assert stream == pdf.read()
    assert_signed_revisions(stream, _signers(order))


@pytest.mark.parametrize("source", ["bytes", "path", "pathlike", "reader"])
def test_fill_signs_two_ids_without_passwords(
    sample_template_with_full_key, tmp_path, source
):
    def give(key):
        identity = make_signer_id(SIGNERS[key])
        path = tmp_path / f"{key}.p12"
        path.write_bytes(identity)
        return {
            "bytes": identity,
            "path": str(path),
            "pathlike": path,
            "reader": BytesIO(identity),
        }[source]

    pdf = PdfWrapper(sample_template_with_full_key).fill(
        {key: give(key) for key in PAGE_5[1]}
    )

    assert_signed_revisions(pdf.read(), _signers(PAGE_5[1]))


def test_fill_signs_by_full_names():
    # both fields are named "sign", below fields named "signature" and
    # "second", so only their full names tell them apart
    form = under_parents(
        build_signature_form(
            Fields.SignatureField("second", 1, 300, 100, width=200, height=50)
        ).read(),
        ["signature", "second"],
        "sign",
    )
    pdf = PdfWrapper(form, use_full_widget_name=True)

    pdf.fill(_ids(["second.sign", "signature.sign"]))

    assert_signed_revisions(pdf.read(), _signers(["second.sign", "signature.sign"]))


def test_reject_ambiguous_short_name(monkeypatch):
    form = under_parents(
        build_signature_form(
            Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
            Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
        ).read(),
        ["signature", "second"],
        "sign",
    )
    pdf = PdfWrapper(form)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    loads = record_loads(monkeypatch)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill(
            {
                "third": DigitalSignature(make_signer_id()),
                "sign": DigitalSignature(make_signer_id("John Doe")),
            }
        )

    assert str(error.value) == (
        "Cannot sign signature field 'sign': 2 fields have this key. Use full "
        "names to tell them apart."
    )
    assert loads == []
    assert_wrapper_unchanged(pdf, *before)


@pytest.mark.parametrize(
    "repeated",
    [
        [("Signature17", "john"), ("Signature19", "jane"), ("Signature17", "alex")],
        [("Signature17", "john"), ("Signature17", "john")],
        [("Signature17", "john"), ("Signature17", None)],
        [("Signature19", "drawn"), ("Signature19", "drawn")],
    ],
    ids=["another-id", "same-id", "then-none", "drawn"],
)
def test_reject_repeated_signature_field(
    monkeypatch, image_samples, sample_template_with_full_key, repeated
):
    # the last value would sign the field, or be drawn, and drop the others
    # without an error; so a repeat fails before any ID is read, with the same
    # ID, with None, and for a drawn field too
    pdf = PdfWrapper(sample_template_with_full_key)
    pdf.widgets["Signature19"].draw_on_page = "drawn" in dict(repeated).values()
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    values = {
        "john": DigitalSignature(make_signer_id("John Doe")),
        "jane": DigitalSignature(make_signer_id("Jane Roe")),
        "alex": DigitalSignature(make_signer_id("Alex Poe")),
        "drawn": os.path.join(image_samples, "sample_signature.png"),
        None: None,
    }
    loads = record_loads(monkeypatch)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill(_Pairs([(key, values[value]) for key, value in repeated]))

    assert_error_category(error.value, InvalidOperationError, ValueError)
    assert str(error.value) == (
        f"Cannot fill signature field '{repeated[-1][0]}': the data gives it more "
        "than once."
    )
    assert loads == []
    assert_wrapper_unchanged(pdf, *before)


@pytest.mark.parametrize("draw_on_page", [False, True])
@pytest.mark.parametrize("signing", [False, True])
def test_repeated_image_field_keeps_last(image_samples, draw_on_page, signing):
    # an image field is a Signature widget that never signs, so a repeated
    # one shows its last image, shown in the field or drawn, as before, also
    # in a fill that signs
    first = os.path.join(image_samples, "sample_image.jpg")
    last = os.path.join(image_samples, "sample_png_image.png")
    form = build_signature_form(
        Fields.ImageField("photo", 1, 100, 400, width=300, height=150)
    ).read()

    def prepared():
        pdf = PdfWrapper(form)
        pdf.widgets["photo"].draw_on_page = draw_on_page
        return pdf

    ids = [("signature", DigitalSignature(make_signer_id()))] if signing else []

    stream = prepared().fill(_Pairs([("photo", first), ("photo", last), *ids])).read()

    if not signing:
        assert stream == prepared().fill({"photo": last}).read()
        return
    assert_signed_revisions(stream, _signers(["signature"]))
    if draw_on_page:
        assert_drawn_image(stream, form, "photo", last)
    else:
        assert_image_button(stream, form, "photo", last, (2, 2, 296, 146))


def test_other_repeated_fields_keep_last(sample_template_with_full_key):
    # a repeated text field keeps its last value, as before
    pdf = PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)

    pdf.fill(
        _Pairs(
            [
                ("Nom Prénom P5", "John Doe"),
                ("Signature17", DigitalSignature(make_signer_id("John Doe"))),
                ("Nom Prénom P5", "Jane Roe"),
            ]
        )
    )

    assert_signed_revisions(pdf.read(), _signers(["Signature17"]))
    assert PdfWrapper(pdf.read()).data["Nom Prénom P5"] == "Jane Roe"


# A mixed batch
@pytest.mark.parametrize("order", [["signature", "second"], ["second", "signature"]])
def test_fill_mixed_values_and_signs_two_fields(image_samples, order):
    # one fill gives a text field a generated appearance, shows an image in
    # an image field, draws the image of a signature field, signs two others
    # in either order and leaves another one empty; the first revision has
    # everything but the signatures, and each revision changes only its own
    # signature field
    photo = os.path.join(image_samples, "sample_png_image.png")
    drawing = os.path.join(image_samples, "sample_signature.png")
    form = build_signature_form(
        Fields.TextField("name", 1, 100, 650, width=200, height=30),
        Fields.ImageField("photo", 1, 100, 400, width=300, height=150),
        Fields.SignatureField("drawn", 1, 300, 250, width=150, height=60),
        Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
        Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
    ).read()

    def prepared():
        pdf = PdfWrapper(form, generate_appearance_streams=True)
        pdf.widgets["drawn"].draw_on_page = True
        pdf.widgets["drawn"].preserve_aspect_ratio = False
        return pdf

    values = {"name": "Jane Roe", "photo": photo, "drawn": drawing}
    drawn = prepared().fill({"drawn": drawing}).read()
    unsigned = prepared().fill(values).read()
    pdf = prepared()

    pdf.fill({**values, **_ids(order)})

    stream = pdf.read()
    assert_signed_revisions(stream, _signers(order))
    first, _ = (stream[: each.end] for each in get_revisions(stream))
    assert_signature_widget(first, unsigned, order[0])
    assert_signature_widget(stream, first, order[1])
    assert_ready_to_sign(first)
    assert_image_button(first, drawn, "photo", photo, (2, 2, 296, 146))
    assert_drawn_image(first, form, "drawn", drawing)
    assert_annotations_preserved(form, stream, ["name", "photo", "drawn", *order])
    assert (PdfReader(BytesIO(stream)).get_fields() or {})["third"].get("/V") is None
    data = {
        "name": "Jane Roe",
        "photo": None,
        "signature": None,
        "second": None,
        "third": None,
    }
    assert pdf.data == PdfWrapper(stream).data == data


def test_reopened_default_fill_blocks_batch(monkeypatch, sample_template_with_full_key):
    # a value filled by default has no appearance stream, so opening the PDF
    # again by default can't sign, and no ID is read; opening the same bytes
    # with the generator draws the stream, and both fields sign
    filled = (
        PdfWrapper(sample_template_with_full_key)
        .fill({"Nom Prénom": "Jane Roe"})
        .read()
    )
    pdf = PdfWrapper(filled)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    loads = record_loads(monkeypatch)

    with pytest.raises(InvalidOperationError) as error:
        pdf.fill(_ids(PAGE_5[0]))

    assert "'Nom Prénom'" in str(error.value)
    assert str(error.value).endswith("generate_appearance_streams=True.")
    assert loads == []
    assert_wrapper_unchanged(pdf, *before)
    retried = PdfWrapper(filled, generate_appearance_streams=True)
    retried.fill(_ids(PAGE_5[0]))
    assert_signed_revisions(retried.read(), _signers(PAGE_5[0]))
    assert PdfWrapper(retried.read()).data["Nom Prénom"] == "Jane Roe"


def test_batch_keeps_widgets(sample_template_with_full_key):
    # the wrapper keeps its widget objects; every field is read-only, and the
    # signature fields have no value, there and after opening the PDF again
    pdf = PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)
    widgets = pdf.widgets.copy()

    pdf.fill({"Nom Prénom P5": "Jane Roe", **_ids(PAGE_5[1])}, readonly=True)

    assert all(pdf.widgets[key] is widget for key, widget in widgets.items())
    reopened = PdfWrapper(pdf.read())
    for each in (pdf, reopened):
        assert all(widget.readonly for widget in each.widgets.values())
        assert each.data["Nom Prénom P5"] == "Jane Roe"
        for key in PAGE_5[1]:
            assert each.widgets[key].value is None
            assert each.widgets[key].stream is None
            assert each.data[key] is None


def test_batch_holds_no_credentials(sample_template_with_full_key, tmp_path):
    # neither a failed batch nor a signed one keeps a password, an ID or its
    # private key in the wrapper, its copies and pickles, or the cache, and
    # the error shows none of them
    secrets, sources = [], {}
    for index, key in enumerate(PAGE_5[0]):
        private, certificate = make_signer(f"Batch Signer {index}")
        password = f"batch-pässwörd-{index}"
        identity = make_digital_id(private, certificate, password=password.encode())
        path = tmp_path / f"{key}.p12"
        path.write_bytes(identity)
        sources[key] = (path, password)
        secrets += [
            password,
            identity,
            private.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption()),
        ]
    pdf = PdfWrapper(sample_template_with_full_key)

    def found():
        return find_secrets(
            [
                pdf,
                cache,
                copy.deepcopy(pdf),
                pickle.dumps(pdf),
                repr(pdf),
                repr(pdf.widgets),
                str(pdf.data),
                str(pdf.schema),
            ],
            *secrets,
            DigitalSignature,
            DigitalId,
        )

    with pytest.raises(InvalidInputError) as error:
        pdf.fill(
            {
                "Signature17": DigitalSignature(
                    sources["Signature17"][0], password=sources["Signature17"][1]
                ),
                "Signature19": DigitalSignature(
                    sources["Signature19"][0], password="wrong"
                ),
            }
        )
    assert_hides_secrets(error.value, *secrets, "wrong")
    assert found() == set()

    pdf.fill(
        {
            key: DigitalSignature(path, password=password)
            for key, (path, password) in sources.items()
        }
    )
    assert found() == set()


# Failures
def _fail_second_id(_monkeypatch):
    # the second ID's password is wrong
    return {"Signature19": "wrong"}


def _fail_second_appearance(monkeypatch):
    # the appearance of the second field can't be made
    original = sign.show_signature
    calls = []

    def show(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            msg = "Cannot sign signature field 'Signature19': injected failure."
            raise UnsupportedFeatureValueError(msg)
        return original(*args, **kwargs)

    monkeypatch.setattr(sign, "show_signature", show)
    return {}


def _fail_append(monkeypatch):
    # writing the second revision fails
    original = sign.write_signed

    def write(writer, signature, signer, size, previous=None):
        if previous is not None:
            msg = "Cannot write PDF: the disk is full."
            raise OutputOSError(msg)
        return original(writer, signature, signer, size)

    monkeypatch.setattr(sign, "write_signed", write)
    return {}


FAILURES = {
    "second-id": (_fail_second_id, InvalidInputError, ValueError),
    "second-appearance": (
        _fail_second_appearance,
        UnsupportedFeatureError,
        ValueError,
    ),
    "append": (_fail_append, OutputError, OSError),
}


@pytest.mark.parametrize(
    ("fail", "category", "builtin"), FAILURES.values(), ids=FAILURES
)
def test_failed_batch_changes_nothing(
    monkeypatch, sample_template_with_full_key, tmp_path, fail, category, builtin
):
    # the wrapper, its queued changes, the readers of the IDs and the
    # destination stay as they were, with no signed bytes anywhere, and the
    # same fill succeeds once nothing fails
    passwords = {"Signature17": "john-pässwörd", "Signature19": "jane-pässwörd"}
    identities = {
        key: b"prefix" + make_signer_id(SIGNERS[key], password=password.encode())
        for key, password in passwords.items()
    }
    readers = {key: BytesIO(identity) for key, identity in identities.items()}
    for reader in readers.values():
        reader.seek(len(b"prefix"))

    def values(given):
        return {
            "Nom Prénom P5": "Jane Roe",
            **{
                key: DigitalSignature(readers[key], password=given.get(key, password))
                for key, password in passwords.items()
            },
        }

    def template():
        pdf = PdfWrapper(
            sample_template_with_full_key, generate_appearance_streams=True
        )
        pdf.widgets["Nom Prénom"].font_size = 14
        return pdf

    pdf = template()
    widgets = pdf.widgets.copy()
    hooks = pdf.widgets["Nom Prénom"].hooks_to_trigger.copy()
    destination = tmp_path / "both.pdf"
    destination.write_bytes(b"old")
    loads = record_loads(monkeypatch)
    with monkeypatch.context() as patched:
        given = fail(patched)
        with pytest.raises(category) as error:
            pdf.fill(values(given), readonly=True).write(destination)

    assert_error_category(error.value, category, builtin)
    assert destination.read_bytes() == b"old"
    assert pdf.widgets["Nom Prénom"].hooks_to_trigger == hooks
    assert all(pdf.widgets[key] is widget for key, widget in widgets.items())
    assert not any(widget.readonly for widget in pdf.widgets.values())
    assert [each.tell() for each in readers.values()] == [len(b"prefix")] * 2
    assert_forgotten(loads)
    assert pdf.data == template().data
    assert pdf.read() == template().read()

    pdf.fill(values({}), readonly=True).write(destination)
    assert destination.read_bytes() == pdf.read()
    assert_signed_revisions(pdf.read(), _signers(["Signature17", "Signature19"]))


@pytest.mark.parametrize("failure", ["write", "close", "replace"])
def test_failed_write_keeps_signed_batch(
    monkeypatch, sample_template_with_full_key, tmp_path, failure
):
    # the fill succeeded, so the wrapper keeps both signatures, and writing
    # again gives the same bytes without signing again
    destination = tmp_path / "both.pdf"
    destination.write_bytes(b"old")
    loads = record_loads(monkeypatch)
    pdf = PdfWrapper(sample_template_with_full_key)

    with monkeypatch.context() as patched:
        inject_write_failure(patched, failure)
        with pytest.raises(OutputError):
            pdf.fill(_ids(PAGE_5[0])).write(destination)

    assert destination.read_bytes() == b"old"
    signed = pdf.read()
    assert_signed_revisions(signed, _signers(PAGE_5[0]))
    assert len(loads) == 2
    pdf.write(destination)
    assert destination.read_bytes() == signed
    assert len(loads) == 2


def test_reject_signing_again():
    # a third field of a signed batch can't be signed later, by the same
    # wrapper or by one that opens the signed PDF
    pdf = build_signature_form(
        Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
        Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
    )
    pdf.fill(_ids(["signature", "second"]))
    signed = pdf.read()

    for each in (pdf, PdfWrapper(signed)):
        with pytest.raises(InvalidOperationError) as error:
            each.fill(_ids(["third"]))
        assert str(error.value) == SIGNED
        assert each.read() == signed


# Batches from #2394


def test_fill_signs_two_fields(sample_template_with_full_key, tmp_path):
    pdf = PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)

    pdf.fill(
        {
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
            "Nom Prénom": "Jane Roe",
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
        },
        readonly=True,
    )

    stream = pdf.read()
    assert_signed_revisions(stream, _signers(["Signature19", "Signature17"]))
    first = stream[: get_revisions(stream)[0].end]
    # the later field stayed writable until its own revision
    assert PdfWrapper(first).widgets["Signature17"].readonly is not True
    reopened = PdfWrapper(stream)
    assert all(widget.readonly for widget in reopened.widgets.values())
    assert all(widget.readonly for widget in pdf.widgets.values())
    assert reopened.data["Nom Prénom"] == "Jane Roe"
    assert pdf.data["Signature17"] is None
    assert pdf.data["Signature19"] is None
    path = tmp_path / "signed.pdf"
    pdf.write(path)
    assert path.read_bytes() == stream
    with pytest.raises(InvalidOperationError):
        pdf.fill({"Nom Prénom": "John Doe"})


def test_fill_draws_and_signs_two_fields(image_samples):
    # the drawing and the text are in the first revision, which every
    # signature covers
    pdf = build_signature_form(
        Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
        Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
        Fields.TextField("name", 1, 100, 600),
        generate_appearance_streams=True,
    )
    template = pdf.read()
    pdf.widgets["third"].draw_on_page = True
    pdf.widgets["third"].preserve_aspect_ratio = False
    image = os.path.join(image_samples, "sample_signature.png")

    pdf.fill(
        {
            "name": "Jane Roe",
            "second": DigitalSignature(make_signer_id("John Doe")),
            "third": image,
            "signature": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    stream = pdf.read()
    assert_signed_revisions(stream, _signers(["second", "signature"]))
    assert "third" not in pdf.widgets
    first = stream[: get_revisions(stream)[0].end]
    assert_drawn_image(first, template, "third", image)
    assert PdfWrapper(first).data["name"] == "Jane Roe"


def test_fill_signs_two_fields_by_default(sample_template_with_full_key):
    pdf = PdfWrapper(sample_template_with_full_key)

    pdf.fill(
        {
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    assert_signed_revisions(pdf.read(), _signers(["Signature17", "Signature19"]))


def test_fill_signs_prefilled_form(pdf_samples):
    pdf = PdfWrapper(
        os.path.join(pdf_samples, "sample_template_filled.pdf"),
        generate_appearance_streams=True,
    ).bulk_create_fields(
        [
            Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
            Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
        ]
    )
    data = pdf.data

    pdf.fill(
        {
            "third": DigitalSignature(make_signer_id("Alex Poe")),
            "second": DigitalSignature(make_signer_id("John Doe")),
        }
    )

    assert_signed_revisions(pdf.read(), _signers(["third", "second"]))
    assert PdfWrapper(pdf.read()).data == data


def test_fill_signs_reopened_form(sample_template_with_full_key):
    filled = (
        PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)
        .fill({"Nom Prénom": "Jane Roe"})
        .read()
    )
    pdf = PdfWrapper(filled, generate_appearance_streams=True)

    pdf.fill(
        {
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    assert_signed_revisions(pdf.read(), _signers(["Signature17", "Signature19"]))
    assert PdfWrapper(pdf.read()).data["Nom Prénom"] == "Jane Roe"


def test_fill_checks_appearances_first(monkeypatch, sample_template_with_full_key):
    # the text value has no appearance stream by default, which blocks every
    # signature before any ID is read
    pdf = PdfWrapper(sample_template_with_full_key)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    loads = record_loads(monkeypatch)

    with pytest.raises(InvalidOperationError, match="generate_appearance_streams"):
        pdf.fill(
            {
                "Nom Prénom": "Jane Roe",
                "Signature17": DigitalSignature(make_signer_id("John Doe")),
                "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
            }
        )

    assert loads == []
    assert_wrapper_unchanged(pdf, *before)


def test_failed_append_restores_wrapper(monkeypatch, sample_template_with_full_key):
    pdf = PdfWrapper(sample_template_with_full_key, generate_appearance_streams=True)
    before = (pdf.read(), pdf.widgets.copy(), pdf.data)
    readers = [BytesIO(b"prefix" + make_signer_id(name)) for name in ("A", "B")]
    for each in readers:
        each.seek(len(b"prefix"))
    values = {
        "Nom Prénom": "Jane Roe",
        "Signature17": DigitalSignature(readers[0]),
        "Signature19": DigitalSignature(readers[1]),
    }
    original = sign.write_signed

    def fails_to_append(writer, signature, signer, size, previous=None):
        if previous is not None:
            msg = "Cannot write PDF: the disk is full."
            raise OutputOSError(msg)
        return original(writer, signature, signer, size)

    monkeypatch.setattr(sign, "write_signed", fails_to_append)
    loads = record_loads(monkeypatch)

    with pytest.raises(OutputError, match="the disk is full"):
        pdf.fill(values, readonly=True)

    # nothing is signed or kept, and the IDs can be read again
    assert_wrapper_unchanged(pdf, *before)
    assert not any(widget.readonly for widget in pdf.widgets.values())
    assert [each.tell() for each in readers] == [len(b"prefix")] * 2
    assert_forgotten(loads)
    monkeypatch.setattr(sign, "write_signed", original)
    pdf.fill(values, readonly=True)
    assert_signed_revisions(
        pdf.read(),
        [
            ("Signature17", get_fingerprint("A")),
            ("Signature19", get_fingerprint("B")),
        ],
    )


def test_fill_reads_shared_id_once(monkeypatch, sample_template_with_full_key):
    loads = record_loads(monkeypatch)
    source = BytesIO(make_signer_id())

    pdf = PdfWrapper(sample_template_with_full_key).fill(
        {"Signature17": source, "Signature19": source}
    )

    assert [key for key, _ in loads] == ["Signature17"]
    fingerprint = get_fingerprint("Jane Roe")
    assert_signed_revisions(
        pdf.read(), [("Signature17", fingerprint), ("Signature19", fingerprint)]
    )


def test_fill_lists_fields_once(monkeypatch, sample_template_with_full_key):
    # output processing runs once, for the first revision
    calls = []
    original = output.sync_writer_fields

    def listed(writer):
        calls.append(writer)
        original(writer)

    monkeypatch.setattr(sign, "sync_writer_fields", listed)

    PdfWrapper(sample_template_with_full_key).fill(
        {
            "Signature17": DigitalSignature(make_signer_id("John Doe")),
            "Signature19": DigitalSignature(make_signer_id("Jane Roe")),
        }
    )

    assert len(calls) == 1
