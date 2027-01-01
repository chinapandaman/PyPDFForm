import os
from datetime import UTC, datetime, timedelta, timezone
from io import BytesIO

import pikepdf
import pytest
from cryptography import x509
from cryptography.x509.oid import NameOID
from pikepdf import Array, Dictionary, Name, Pdf, String
from pypdf import PdfReader
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from PyPDFForm import (
    Fields,
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PdfWrapper,
    PyPDFFormError,
    UnsupportedFeatureError,
)
from PyPDFForm._lib.backends.pypdf import adapter, byte_range
from PyPDFForm._lib.backends.pypdf.byte_range import add_signature, write_signed
from PyPDFForm._lib.backends.reportlab.fonts import text_width
from PyPDFForm._lib.core.pdf_names import ByteRange
from PyPDFForm._lib.model.digital_signature import DigitalSignature
from PyPDFForm._lib.operations import output, sign
from PyPDFForm._lib.operations.output import sync_writer_fields
from PyPDFForm._lib.operations.sign import sign_field
from tests.support.builders import (
    edit_pdf,
    get_certificate_fingerprint,
    get_field,
    get_fingerprint,
    make_certificate,
    make_digital_id,
    make_key,
    make_signer,
    make_signing_chain,
    shown_group,
    split_widgets,
    with_digest_algorithms,
    with_encryption,
    with_extensions,
    with_field_entry,
    with_flipped_contents_byte,
    with_form_entry,
    with_optional_widget,
    with_parent_cycle,
    with_signature,
    with_split_widgets,
    with_trailing_bytes,
    with_value_above,
)
from tests.support.checks import (
    assert_error_category,
    assert_signature_widget,
    assert_signed_field,
    get_appearance_operations,
    get_signing_time,
)

# the signing time of most tests, in a zone other than UTC, and how /M and
# the appearance write it
WHEN = datetime(2026, 12, 28, 14, 5, 9, tzinfo=timezone(timedelta(hours=-6)))
WHEN_PDF = "D:20261228140509-06'00'"
WHEN_SHOWN = "Date: 2026-12-28 14:05:09 -06:00"
SUBJECT = "Cannot sign signature field '{key}'"
ONE_WIDGET = "PyPDFForm signs a field with one widget, which a page lists once."
ONE_PATH = (
    "the form's /Fields and /Kids must lead to its widget once, through its "
    "/Parent entries."
)
NO_ROOM = "its widget's border leaves no room for the signature's text."
NO_ROOM_SHOWN = (
    "its widget's border leaves no room for the signature's text in what its "
    "page shows (/MediaBox and /CropBox)."
)
NO_ZOOM = (
    "its widget has the NoZoom flag, so the signature text may be clipped at "
    "other zoom levels."
)
NO_ROTATE = (
    "its widget has the NoRotate flag, so the signature text may be clipped "
    "when the page or view is rotated."
)
# the height of Helvetica's letters above and below the baseline, in units
# of the font size
ASCENT, DESCENT = 0.718, 0.207
# the entries of a signature dictionary that PyPDFForm writes
ENTRIES = {
    "/Type",
    "/Filter",
    "/SubFilter",
    "/M",
    "/Name",
    "/ByteRange",
    "/Contents",
}
LOCKED = 1 << 7


# a digital ID that can't be read, so a test that expects another error
# shows that it comes before the ID is read
_UNREAD_ID = DigitalSignature(b"not an ID")


def _digital_signature(name="Jane Roe"):
    # the digital ID of make_signer's key and certificate for this name
    return DigitalSignature(make_digital_id(*make_signer(name)))


def _sign(stream, key="signature", signature=None, **options):
    # signs the field with the key with Jane Roe's digital ID at WHEN
    options.setdefault("when", WHEN)
    return sign_field(stream, key, signature or _digital_signature(), **options)


def _assert_signed(signed, template, name="signature", signer="Jane Roe"):
    # #2388's checks of the signed field's widget and of its signature
    assert_signature_widget(signed, template, name)
    assert_signed_field(signed, name, get_fingerprint(signer))


def _error(stream, key="signature", signature=None, **options):
    # the error that signing the field raises
    with pytest.raises(PyPDFFormError) as error:
        _sign(stream, key, signature, **options)
    return error.value


def _message(key, reason):
    return f"{SUBJECT.format(key=key)}: {reason}"


def _signature_value(signed, name="signature"):
    # the signature dictionary of the field with this fully qualified name,
    # in a PDF that the caller closes
    pdf = Pdf.open(BytesIO(signed))
    for page in pdf.pages:
        for annot in page.get("/Annots", []):
            field = annot.get("/Parent", annot) if "/T" not in annot else annot
            if str(field.get("/T")) == name:
                return pdf, field, field.V
    pytest.fail(f"No field named {name}.")


def _shown_lines(signed, name="signature"):
    # the lines of text that the field's appearance shows
    return [
        operands[-1]
        for operator, operands in get_appearance_operations(signed, name)
        if operator in ("Tj", "'")
    ]


def _shown_bytes(signed, name="signature"):
    # the bytes of each line of text of the field's appearance
    with Pdf.open(BytesIO(signed)) as pdf:
        for page in pdf.pages:
            for annot in page.get("/Annots", []):
                if str(annot.get("/T")) == name:
                    return [
                        bytes(operands[-1])
                        for operands, operator in pikepdf.parse_content_stream(
                            annot.AP.N
                        )
                        if str(operator) in ("Tj", "'")
                    ]
    pytest.fail(f"No widget named {name}.")


def _font_size(signed, name="signature"):
    (size,) = [
        operands[1]
        for operator, operands in get_appearance_operations(signed, name)
        if operator == "Tf"
    ]
    return size


def _with_copy(stream, name="signature"):
    # adds a signature field "copy" whose kid "signature" is a widget below
    # the field with this name on its page, so two fields have this short
    # name and the full names tell them apart
    def change(pdf):
        original = get_field(pdf, name)
        copy = pdf.make_indirect(Dictionary(T=String("copy"), Kids=Array()))
        widget = pdf.make_indirect(Dictionary(original))
        del widget["/AP"]
        widget.Parent = copy
        x0, y0, x1, y1 = (float(each) for each in original.Rect)
        widget.Rect = Array([x0, y0 - 100, x1, y1 - 100])
        copy.Kids.append(widget)
        pdf.pages[0].Annots.append(widget)
        pdf.Root.AcroForm.Fields.append(copy)

    return edit_pdf(stream, change)


def _without_listed_fields(stream):
    # the form lists no fields, while the page keeps their widgets; pypdf
    # writes it, since pikepdf warns about such a PDF
    writer = adapter.field_writer(stream)
    form = adapter.get_dictionary(writer.root_object, "/AcroForm")
    assert form is not None
    form[NameObject("/Fields")] = ArrayObject()
    return adapter.write_pdf(writer)


def _with_header(stream, version):
    # the PDF with another version in its header, which has as many bytes
    assert stream.startswith(b"%PDF-1.5")
    return f"%PDF-{version}".encode() + stream[len(b"%PDF-1.5") :]


# Signing a field
def test_signs_field(sample_template_with_signature):
    # the field gets a signature that covers the whole PDF, which reads the
    # field without a value, as the blank template and Acrobat's save do
    template = sample_template_with_signature
    signed = _sign(template)

    assert signed.startswith(b"%PDF-1.6\n")
    _assert_signed(signed, template)
    assert PdfWrapper(signed).data == {"signature": None}


def test_signature_dictionary(sample_template_with_signature):
    # the value is an indirect dictionary with direct entries: the type,
    # the handler, the format, the signing time, the signer's name, and the
    # /ByteRange and /Contents that the signature fills in; the signature
    # has the same signing time
    signed = _sign(sample_template_with_signature)
    pdf, field, value = _signature_value(signed)
    with pdf:
        assert field.V.is_indirect
        assert set(value.keys()) == ENTRIES
        assert not any(value[key].is_indirect for key in ENTRIES)
        assert value.Type == Name.Sig
        assert value.Filter == Name("/Adobe.PPKLite")
        assert value.SubFilter == Name("/adbe.pkcs7.detached")
        assert str(value.M) == WHEN_PDF
        assert str(value.Name) == "Jane Roe"
    assert _signing_time(signed) == ("utc_time", WHEN.astimezone(UTC))


def test_signature_appearance(sample_template_with_signature):
    # the template's border, then the name and the signing time in 12 point
    # Helvetica, inside the border and centered from top to bottom; no
    # branding, and the font is the appearance's own
    signed = _sign(sample_template_with_signature)

    assert get_appearance_operations(signed, "signature") == [
        ("q", []),
        ("RG", [0.0, 0.0, 0.0]),
        ("w", [1.0]),
        ("re", [0.5, 0.5, 211.0, 76.0]),
        ("S", []),
        ("Q", []),
        ("q", []),
        ("re", [1.0, 1.0, 210.0, 75.0]),
        ("W", []),
        ("n", []),
        ("BT", []),
        ("Tf", ["/Helv", 12.0]),
        ("g", [0.0]),
        ("TL", [14.4]),
        ("Td", [2.0, 41.392]),
        ("Tj", ["Digitally signed by Jane Roe"]),
        ("'", [WHEN_SHOWN]),
        ("ET", []),
        ("Q", []),
    ]
    with Pdf.open(BytesIO(signed)) as pdf:
        widget = pdf.pages[0].Annots[0]
        appearance = widget.AP.N
        assert list(appearance.BBox) == [0, 0, 212, 77]
        assert list(appearance.Matrix) == [1, 0, 0, 1, 0, 0]
        font = appearance.Resources.Font.Helv
        assert (font.Type, font.Subtype, font.BaseFont, font.Encoding) == (
            Name.Font,
            Name.Type1,
            Name.Helvetica,
            Name.WinAnsiEncoding,
        )
        assert b"Adobe" not in appearance.read_bytes()


@pytest.mark.parametrize("width", [212, 60])
def test_long_name_shrinks_then_clips(sample_template_with_signature, width):
    # a long name makes the text smaller, so its widest line fits between
    # the borders, down to 4 points; text too long even then is shown in
    # full and clipped at the border
    name = "Jane Roe " * 7
    template = with_field_entry(
        sample_template_with_signature,
        "signature",
        "/Rect",
        Array([107.5, 688, 107.5 + width, 765]),
    )
    signed = _sign(template, signature=_digital_signature(name))
    first = f"Digitally signed by {name}"

    _assert_signed(signed, template, signer=name)
    assert _shown_lines(signed) == [first, WHEN_SHOWN]
    expected = max(4.0, (width - 4) / text_width(first, "Helvetica", 1))
    assert _font_size(signed) == pytest.approx(expected, abs=1e-3)
    assert (_font_size(signed) == 4.0) is (width == 60)


@pytest.mark.parametrize(
    ("name", "first", "entry"),
    [
        ("José Müller", "Digitally signed by José Müller", "José Müller"),
        ("山田太郎", "Digitally signed", "山田太郎"),
        ("Jane\u200bRoe", "Digitally signed", "Jane\u200bRoe"),
        ("   ", "Digitally signed", "   "),
    ],
)
def test_signer_names(sample_template_with_signature, name, first, entry):
    # Helvetica shows a name that WinAnsiEncoding has, and a neutral line
    # instead of one with characters it lacks, invisible ones or nothing to
    # show; /Name is the name, whatever it has
    template = sample_template_with_signature
    signed = _sign(template, signature=_digital_signature(name))

    _assert_signed(signed, template, signer=name)
    assert _shown_bytes(signed) == [
        first.encode("cp1252"),
        WHEN_SHOWN.encode("cp1252"),
    ]
    pdf, _, value = _signature_value(signed)
    with pdf:
        assert str(value.Name) == entry


def test_signer_without_common_name(sample_template_with_signature):
    # a certificate without a common name gives no /Name and the neutral line
    key = make_key()
    certificate = make_certificate(
        key, x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Acme")])
    )
    template = sample_template_with_signature
    signed = _sign(
        template, signature=DigitalSignature(make_digital_id(key, certificate))
    )

    assert_signature_widget(signed, template, "signature")
    assert_signed_field(signed, "signature", get_certificate_fingerprint(certificate))
    assert _shown_lines(signed) == ["Digitally signed", WHEN_SHOWN]
    pdf, _, value = _signature_value(signed)
    with pdf:
        assert set(value.keys()) == ENTRIES - {"/Name"}


@pytest.mark.parametrize(
    ("rotation", "matrix", "box"),
    [
        (90, [0, 1, -1, 0, 0, 0], [0, 0, 77, 212]),
        (180, [-1, 0, 0, -1, 0, 0], [0, 0, 212, 77]),
        (270, [0, -1, 1, 0, 0, 0], [0, 0, 77, 212]),
    ],
)
def test_rotated_widget(sample_template_with_signature, rotation, matrix, box):
    # the appearance of a widget that its /MK rotates is drawn upright in a
    # box with the rotated size, which /Matrix turns to fit the rectangle
    template = with_field_entry(
        sample_template_with_signature,
        "signature",
        "/MK",
        Dictionary(BC=Array([0, 0, 0]), R=rotation),
    )
    signed = _sign(template)

    _assert_signed(signed, template)
    with Pdf.open(BytesIO(signed)) as pdf:
        appearance = pdf.pages[0].Annots[0].AP.N
        assert list(appearance.Matrix) == matrix
        assert list(appearance.BBox) == box
    width, height = box[2], box[3]
    assert ("re", [1.0, 1.0, width - 2.0, height - 2.0]) in get_appearance_operations(
        signed, "signature"
    )


def test_widget_border_and_background(sample_template_with_signature):
    # a beveled border, twice as wide inside, and a background are painted
    # as for other fields, and the text stays inside them
    template = with_field_entry(
        with_field_entry(
            sample_template_with_signature,
            "signature",
            "/MK",
            Dictionary(BC=Array([1, 0, 0]), BG=Array([1, 1, 0])),
        ),
        "signature",
        "/BS",
        Dictionary(W=3, S=Name("/B")),
    )
    signed = _sign(template)
    operations = get_appearance_operations(signed, "signature")

    _assert_signed(signed, template)
    assert operations[:4] == [
        ("q", []),
        ("rg", [1.0, 1.0, 0.0]),
        ("re", [0.0, 0.0, 212.0, 77.0]),
        ("f", []),
    ]
    assert ("RG", [1.0, 0.0, 0.0]) in operations
    clip = operations.index(("W", [])) - 1
    assert operations[clip] == ("re", [6.0, 6.0, 200.0, 65.0])
    (move,) = [operands for operator, operands in operations if operator == "Td"]
    assert move[0] == 12.0


@pytest.mark.parametrize(
    ("background", "text"),
    [
        (None, 0.0),
        ([0], 1.0),
        ([1], 0.0),
        ([0.5], 0.0),
        ([0.3], 1.0),
        ([0, 0, 0.5], 1.0),
        ([1, 1, 0], 0.0),
        ([0.8, 0, 0], 1.0),
        ([0, 0, 0, 1], 1.0),
        ([0, 0, 0, 0], 0.0),
        ([0, 0, 1, 0], 0.0),
    ],
)
def test_text_contrasts_with_background(
    sample_template_with_signature, background, text
):
    # the text is black, or white on a background that white contrasts with
    # more, so it can be seen
    characteristics = Dictionary(BC=Array([0, 0, 0]))
    if background is not None:
        characteristics.BG = Array(background)
    template = with_field_entry(
        sample_template_with_signature, "signature", "/MK", characteristics
    )
    signed = _sign(template)
    operations = get_appearance_operations(signed, "signature")

    _assert_signed(signed, template)
    if background is None:
        assert ("f", []) not in operations
    else:
        operator = {1: "g", 3: "rg", 4: "k"}[len(background)]
        assert operations[1] == (operator, [float(each) for each in background])
    start = operations.index(("BT", []))
    assert operations[start + 2] == ("g", [text])


def test_small_widget_uses_clip_box(sample_template_with_signature):
    # a widget too small for the text inside the border shows it from the
    # border, at the smallest size, clipped
    template = with_field_entry(
        sample_template_with_signature,
        "signature",
        "/Rect",
        Array([100, 700, 104, 703]),
    )
    signed = _sign(template)
    operations = get_appearance_operations(signed, "signature")

    _assert_signed(signed, template)
    assert _font_size(signed) == 4.0
    (move,) = [operands for operator, operands in operations if operator == "Td"]
    assert move[0] == 1.0


def _with_border(stream, rect, border, characteristics):
    # the widget gets a rectangle, a border style and appearance
    # characteristics
    for key, value in (("/Rect", rect), ("/BS", border), ("/MK", characteristics)):
        stream = with_field_entry(stream, "signature", key, value)
    return stream


def _clip(signed):
    # the rectangle that the appearance clips its text to
    operations = get_appearance_operations(signed, "signature")
    return operations[operations.index(("W", [])) - 1]


def _assert_text_in(signed, clip, room=None):
    # the appearance clips its text to "clip", (x, y, width, height), and
    # each line, from its left to its right and from below its letters to
    # above them, is inside "room", or the clip
    operations = get_appearance_operations(signed, "signature")
    size = _font_size(signed)
    ((leading,),) = [operands for operator, operands in operations if operator == "TL"]
    ((x, baseline),) = [
        operands for operator, operands in operations if operator == "Td"
    ]
    left, bottom, width, height = room or clip
    lines = _shown_lines(signed)

    assert _clip(signed) == ("re", clip)
    assert len(lines) == 2
    for index, line in enumerate(lines):
        y = baseline - index * leading
        assert x >= left
        assert x + text_width(line, "Helvetica", size) <= left + width + 1e-3
        assert y - DESCENT * size >= bottom
        assert y + ASCENT * size <= bottom + height


@pytest.mark.parametrize(
    ("border", "characteristics"),
    [
        (Dictionary(W=5, S=Name.S), Dictionary(BG=Array([1]))),
        (Dictionary(W=5, S=Name("/B")), Dictionary(BG=Array([1]))),
        (Dictionary(W=5, S=Name.S), Dictionary(BC=Array(), BG=Array([1]))),
        (Dictionary(W=0), Dictionary(BC=Array([0]), BG=Array([1]))),
    ],
)
def test_unpainted_border_takes_no_room(
    sample_template_with_signature, border, characteristics
):
    # a border without a color or a width isn't painted, so the text has the
    # whole widget, here 10 points high, which fits both lines at 4 1/6 points
    template = _with_border(
        sample_template_with_signature,
        Array([100, 700, 300, 710]),
        border,
        characteristics,
    )
    signed = _sign(template)

    _assert_signed(signed, template)
    assert ("S", []) not in get_appearance_operations(signed, "signature")
    assert _clip(signed) == ("re", [0.0, 0.0, 200.0, 10.0])
    assert _font_size(signed) == pytest.approx(10 / 2.4, abs=1e-3)
    assert _shown_lines(signed) == ["Digitally signed by Jane Roe", WHEN_SHOWN]


@pytest.mark.parametrize(
    ("rect", "border", "rotation"),
    [
        ([100, 700, 300, 710], Dictionary(W=5, S=Name.S), None),
        ([100, 700, 300, 712], Dictionary(W=3, S=Name("/B")), None),
        ([100, 700, 300, 712], Dictionary(W=3, S=Name.I), None),
        ([100, 700, 110, 800], Dictionary(W=5, S=Name.D), None),
        ([100, 700, 300, 710], Dictionary(W=10, S=Name.U), None),
        # unturned, this widget would have room beside its underline; turned,
        # the underline is along the bottom of an appearance 10 points high
        ([100, 600, 110, 800], Dictionary(W=10, S=Name.U), 90),
    ],
)
def test_painted_border_leaves_no_room(
    sample_template_with_signature, rect, border, rotation
):
    # a painted border, twice as wide inside when beveled or inset, that
    # leaves no area for the text, across or up, can't show the signature,
    # nor can an underline as high as the widget's appearance; this is
    # checked before the digital ID is read
    characteristics = Dictionary(BC=Array([0]), BG=Array([1]))
    if rotation is not None:
        characteristics.R = rotation
    template = _with_border(
        sample_template_with_signature, Array(rect), border, characteristics
    )
    error = _error(template, signature=_UNREAD_ID)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message("signature", NO_ROOM)


def test_painted_border_leaves_some_room(sample_template_with_signature):
    # a painted border that leaves some area clips the text to it
    template = _with_border(
        sample_template_with_signature,
        Array([100, 700, 300, 712]),
        Dictionary(W=5, S=Name.S),
        Dictionary(BC=Array([0]), BG=Array([1])),
    )
    signed = _sign(template)

    _assert_signed(signed, template)
    assert _clip(signed) == ("re", [5.0, 5.0, 190.0, 2.0])
    assert _font_size(signed) == 4.0


@pytest.mark.parametrize(
    ("rect", "rotation", "clip", "room"),
    [
        # an underline 10 points wide leaves the 10 points above it of a
        # widget 20 points high, where both lines fit at 4 1/6 points
        ([100, 700, 300, 720], None, [0.0, 10.0, 200.0, 10.0], None),
        # in a higher widget, the text is twice as high as the underline
        ([100, 700, 300, 760], None, [0.0, 10.0, 200.0, 50.0], [0, 20, 200, 40]),
        # turned, the underline is at the bottom of the appearance
        ([100, 600, 120, 800], 90, [0.0, 10.0, 200.0, 10.0], None),
    ],
)
def test_underline_takes_room_at_bottom(
    sample_template_with_signature, rect, rotation, clip, room
):
    # an underline (/BS/S /U) is painted along the bottom edge only, so it
    # takes no room at the other edges
    characteristics = Dictionary(BC=Array([0]), BG=Array([1]))
    if rotation is not None:
        characteristics.R = rotation
    template = _with_border(
        sample_template_with_signature,
        Array(rect),
        Dictionary(W=10, S=Name.U),
        characteristics,
    )
    signed = _sign(template)

    _assert_signed(signed, template)
    _assert_text_in(signed, clip, room)
    assert ("l", [200.0, 5.0]) in get_appearance_operations(signed, "signature")


@pytest.mark.parametrize(
    ("flags", "expected"),
    [(None, LOCKED), (4, 4 | LOCKED), (4 | 256, 4 | 256 | LOCKED), (LOCKED, LOCKED)],
)
def test_widget_flags(sample_template_with_signature, flags, expected):
    # the widget keeps its flags, such as Print and ToggleNoView, and gets
    # Locked
    def change(pdf):
        widget = get_field(pdf, "signature")
        if flags is None:
            del widget["/F"]
        else:
            widget.F = flags

    template = edit_pdf(sample_template_with_signature, change)
    signed = _sign(template)

    _assert_signed(signed, template)
    with Pdf.open(BytesIO(signed)) as pdf:
        assert expected == pdf.pages[0].Annots[0].F


def test_appearance_states_removed(sample_template_with_signature):
    # a normal appearance with states, a down and a rollover appearance and
    # an appearance state give way to the normal appearance of the signature
    def change(pdf):
        widget = get_field(pdf, "signature")
        normal = widget.AP.N
        widget.AP = Dictionary(N=Dictionary(On=normal, Off=normal), D=normal, R=normal)
        widget.AS = Name.On

    template = edit_pdf(sample_template_with_signature, change)
    signed = _sign(template)

    _assert_signed(signed, template)
    with Pdf.open(BytesIO(signed)) as pdf:
        widget = pdf.pages[0].Annots[0]
        assert "/AS" not in widget
        assert list(widget.AP.keys()) == ["/N"]


def test_shared_appearance_kept(sample_template_with_signature):
    # another widget that shares the signed widget's appearance dictionary
    # keeps it, with its down and rollover appearances
    def change(pdf):
        first = get_field(pdf, "signature")
        second = get_field(pdf, "copy").Kids[0]
        shared = pdf.make_indirect(Dictionary(N=first.AP.N, D=first.AP.N, R=first.AP.N))
        first.AP = second.AP = shared

    template = edit_pdf(_with_copy(sample_template_with_signature), change)
    signed = _sign(template, use_full_widget_name=True)

    _assert_signed(signed, template)
    with Pdf.open(BytesIO(signed)) as pdf:
        copy = get_field(pdf, "copy").Kids[0]
        assert sorted(copy.AP.keys()) == ["/D", "/N", "/R"]
        assert list(get_field(pdf, "signature").AP.keys()) == ["/N"]


@pytest.mark.parametrize("flags", [None, 1, 3])
def test_form_signature_flags(sample_template_with_signature, flags):
    # the form gets both signature flags, whatever it had
    template = sample_template_with_signature
    if flags is not None:
        template = with_form_entry(template, "/SigFlags", flags)

    _assert_signed(_sign(template), template)


def test_overlap_sample_is_eligible(pdf_samples):
    # a form with /SigFlags 1 and an empty signature field isn't signed
    with open(
        os.path.join(
            pdf_samples, "signature", "sample_template_with_signature_overlap.pdf"
        ),
        "rb",
    ) as f:
        template = f.read()

    _assert_signed(_sign(template), template)


# Signing times
def test_time_without_zone(sample_template_with_signature):
    # a time without a time zone is in the computer's
    when = datetime(2026, 12, 28, 14, 5, 9)  # noqa: DTZ001
    local = when.astimezone()
    offset = local.strftime("%z")
    signed = _sign(sample_template_with_signature, when=when)

    pdf, _, value = _signature_value(signed)
    with pdf:
        assert str(value.M) == f"D:20261228140509{offset[:3]}'{offset[3:]}'"
    assert _shown_lines(signed)[1] == (
        f"Date: 2026-12-28 14:05:09 {offset[:3]}:{offset[3:]}"
    )


def test_time_in_utc(sample_template_with_signature):
    # a time in UTC stays in UTC, to the second
    when = datetime(2026, 12, 28, 20, 5, 9, 999999, tzinfo=UTC)
    signed = _sign(sample_template_with_signature, when=when)

    pdf, _, value = _signature_value(signed)
    with pdf:
        assert str(value.M) == "D:20261228200509+00'00'"
    assert _shown_lines(signed)[1] == "Date: 2026-12-28 20:05:09 +00:00"


def test_time_now(sample_template_with_signature):
    # without a time, the signing time is now, in the computer's time zone
    before = datetime.now(UTC).replace(microsecond=0)
    signed = _sign(sample_template_with_signature, when=None)
    after = datetime.now(UTC)

    pdf, _, value = _signature_value(signed)
    with pdf:
        text = str(value.M)
    when = datetime.strptime(
        text[2:16] + text[16:22].replace("'", ""), "%Y%m%d%H%M%S%z"
    )
    assert before <= when <= after
    assert when.utcoffset() == datetime.now(UTC).astimezone().utcoffset()
    zone = f"{text[16:19]}:{text[20:22]}"
    assert _shown_lines(signed)[1] == f"Date: {when:%Y-%m-%d %H:%M:%S} {zone}"
    assert _signing_time(signed) == ("utc_time", when.astimezone(UTC))


# Versions
@pytest.mark.parametrize(
    ("version", "expected"),
    [("1.4", "1.6"), ("1.5", "1.6"), ("1.7", "1.7"), ("2.0", "2.0")],
)
def test_header_version(sample_template_with_signature, version, expected):
    # the header has at least 1.6, which signatures with SHA-256 need
    template = _with_header(sample_template_with_signature, version)
    signed = _sign(template)

    assert signed.startswith(f"%PDF-{expected}\n".encode())
    _assert_signed(signed, template)


def test_catalog_version_and_extensions_kept(sample_template_with_signature):
    # the catalog's /Version and /Extensions stay
    template = edit_pdf(
        sample_template_with_signature,
        lambda pdf: pdf.Root.__setitem__("/Version", Name("/1.7")),
    )
    template = with_extensions(
        template, {"/ADBE": {"/BaseVersion": "/1.7", "/ExtensionLevel": 8}}
    )
    signed = _sign(template)

    _assert_signed(signed, template)
    with Pdf.open(BytesIO(signed)) as pdf:
        assert pdf.Root.Version == Name("/1.7")
        assert pdf.Root.Extensions.ADBE.BaseVersion == Name("/1.7")
        assert pdf.Root.Extensions.ADBE.ExtensionLevel == 8


# Finding the field
def test_separate_widget(sample_template_with_signature):
    # a field whose widget is its kid, which inherits /FT, gets the value
    template = with_split_widgets(sample_template_with_signature, "signature", 1)
    signed = _sign(template)

    _assert_signed(signed, template)
    with Pdf.open(BytesIO(signed)) as pdf:
        assert "/V" not in pdf.pages[0].Annots[0]
        assert "/FT" not in pdf.pages[0].Annots[0]


def test_short_and_full_names(sample_template_with_signature):
    # two fields with the same short name are told apart by full names
    template = _with_copy(sample_template_with_signature)
    error = _error(template)

    assert_error_category(error, InvalidOperationError, ValueError)
    assert str(error) == _message(
        "signature", "2 fields have this key. Use full names to tell them apart."
    )
    _assert_signed(_sign(template, use_full_widget_name=True), template)
    _assert_signed(
        _sign(template, "copy.signature", use_full_widget_name=True),
        template,
        "copy.signature",
    )


def test_created_field(sample_template_with_signature):
    # a field that PyPDFForm creates can be signed
    template = (
        PdfWrapper(sample_template_with_signature)
        .bulk_create_fields(
            [Fields.SignatureField("created", 1, 100, 400, width=200, height=60)]
        )
        .read()
    )
    signed = _sign(template, "created")

    _assert_signed(signed, template, "created")


def test_unlisted_field(sample_template_with_signature):
    # a field that a page has and the form doesn't list is listed and signed
    template = _without_listed_fields(sample_template_with_signature)
    signed = _sign(template)

    _assert_signed(signed, PdfWrapper(template).read())


def test_missing_field(sample_template_with_signature):
    error = _error(sample_template_with_signature, "missing")

    assert_error_category(error, InvalidInputError, ValueError)
    assert str(error) == _message("missing", "the PDF has no field with this key.")


def test_other_field_type(template_stream):
    error = _error(template_stream, "test")

    assert_error_category(error, InvalidInputError, ValueError)
    assert str(error) == _message("test", "the field isn't a signature field.")


def test_unchecked_digital_id(sample_template_with_signature):
    # the PDF is checked before the digital ID is read
    error = _error(
        sample_template_with_signature, "missing", DigitalSignature(b"not an ID")
    )

    assert str(error) == _message("missing", "the PDF has no field with this key.")


def _without_page_widget(pdf):
    pdf.pages[0].Annots = Array()


def _with_two_widgets(pdf):
    split_widgets(pdf, get_field(pdf, "signature"), 2)


def _with_listed_twice(pdf):
    widget = pdf.pages[0].Annots[0]
    pdf.pages[0].Annots.append(widget)


def _with_widget_kid(pdf):
    widget = get_field(pdf, "signature")
    kid = pdf.make_indirect(Dictionary(T=String("kid"), Parent=widget))
    widget.Kids = Array([kid])


def _with_type_mismatch(pdf):
    (widget,) = split_widgets(pdf, get_field(pdf, "signature"))
    widget.FT = Name.Sig
    get_field(pdf, "signature").FT = Name.Tx


def _with_read_only(pdf):
    get_field(pdf, "signature").Ff = 1


def _with_lock(pdf):
    get_field(pdf, "signature").Lock = Dictionary(
        Type=Name("/SigFieldLock"), Action=Name.All
    )


def _with_seed_values_above(pdf):
    (widget,) = split_widgets(pdf, get_field(pdf, "signature"))
    widget.SV = Dictionary(Type=Name("/SV"), Ff=1)


def _with_other_page(pdf):
    get_field(pdf, "signature").P = pdf.Root


def _with_direct_page(pdf):
    get_field(pdf, "signature").P = Dictionary(Type=Name.Page)


def _with_flags(flags):
    def change(pdf):
        get_field(pdf, "signature").F = flags

    return change


def _with_rect(rect):
    def change(pdf):
        get_field(pdf, "signature").Rect = Array(rect)

    return change


@pytest.mark.parametrize(
    ("change", "category", "reason"),
    [
        (
            _without_page_widget,
            UnsupportedFeatureError,
            "the field has no widget on a page.",
        ),
        (_with_two_widgets, UnsupportedFeatureError, ONE_WIDGET),
        (_with_listed_twice, UnsupportedFeatureError, ONE_WIDGET),
        (_with_widget_kid, UnsupportedFeatureError, ONE_WIDGET),
        (
            _with_type_mismatch,
            UnsupportedFeatureError,
            "the field's type isn't its widget's.",
        ),
        (_with_read_only, InvalidOperationError, "the field is read-only."),
        (
            _with_lock,
            UnsupportedFeatureError,
            "the field has a lock (/Lock), which PyPDFForm doesn't support.",
        ),
        (
            _with_seed_values_above,
            UnsupportedFeatureError,
            "the field has seed values (/SV), which PyPDFForm doesn't support.",
        ),
        (
            _with_other_page,
            UnsupportedFeatureError,
            "its widget names another page (/P) than the one it is on.",
        ),
        (
            _with_direct_page,
            UnsupportedFeatureError,
            "its widget names another page (/P) than the one it is on.",
        ),
        (_with_flags(4 | 2), UnsupportedFeatureError, "its widget is hidden."),
        (_with_flags(4 | 32), UnsupportedFeatureError, "its widget is hidden."),
        (
            _with_flags(String("4")),
            UnsupportedFeatureError,
            "its widget's flags (/F) aren't an integer.",
        ),
        (
            _with_rect([100, 700, 100, 750]),
            UnsupportedFeatureError,
            "its widget's rectangle has no area.",
        ),
        (
            _with_rect([100, 700, 300, 700]),
            UnsupportedFeatureError,
            "its widget's rectangle has no area.",
        ),
    ],
)
def test_field_rejected(sample_template_with_signature, change, category, reason):
    error = _error(edit_pdf(sample_template_with_signature, change))

    assert_error_category(error, category, ValueError)
    assert str(error) == _message("signature", reason)


def _edit_with_pypdf(stream, change):
    # calls "change" with a pypdf writer of the PDF; pikepdf warns about
    # widgets that the form's fields don't lead to, and pushes inherited page
    # boundaries down to the pages
    writer = adapter.field_writer(stream)
    change(writer)
    return adapter.write_pdf(writer)


def _with_inherited_page_entry(stream, key, value):
    # the root /Pages node of the page tree has the entry, which the page
    # inherits, since it has none of its own
    def change(writer):
        writer.root_object["/Pages"].get_object()[NameObject(key)] = value

    template = _edit_with_pypdf(stream, change)
    reader = PdfReader(BytesIO(template))
    assert key not in reader.trailer["/Root"]["/Pages"]["/Kids"][0].get_object()
    return template


def _page_widget(writer):
    return writer.pages[0]["/Annots"][0].get_object()


def _form_fields(writer):
    # the form's /Fields array, to change in place
    form = adapter.get_dictionary(writer.root_object, "/AcroForm")
    assert form is not None
    fields = form["/Fields"].get_object()
    assert isinstance(fields, ArrayObject)
    return fields


def _with_copied_kid(writer):
    # the field's /Kids lists a copy of its widget instead of the widget on
    # the page, which still names the field as its /Parent
    widget = _page_widget(writer)
    field = widget["/Parent"].get_object()
    field[NameObject("/Kids")] = ArrayObject(
        [adapter.add_object(writer, DictionaryObject(widget))]
    )


def _with_other_owner(writer):
    # another field lists the widget in its /Kids too, or lists the field
    # merged with it, which has no /Parent
    widget = _page_widget(writer)
    other = DictionaryObject(
        {
            NameObject("/T"): TextStringObject("other"),
            NameObject("/Kids"): ArrayObject([widget.indirect_reference]),
        }
    )
    _form_fields(writer).append(adapter.add_object(writer, other))


def _with_unlisted_parent(writer):
    # the field names "outer" as its /Parent, whose /Kids don't list it
    widget = _page_widget(writer)
    field = widget["/Parent"].get_object()
    outer = adapter.add_object(
        writer,
        DictionaryObject(
            {
                NameObject("/T"): TextStringObject("outer"),
                NameObject("/Kids"): ArrayObject(),
            }
        ),
    )
    field[NameObject("/Parent")] = outer
    _form_fields(writer).append(outer)


def _with_kid_as_root(writer):
    # the form's /Fields lists the field's widget too, which keeps its
    # /Parent and its place in the field's /Kids
    _form_fields(writer).append(_page_widget(writer).indirect_reference)


def _with_parent_as_root(writer):
    # the field, or the field merged with the widget, below "outer", which
    # lists it in its /Kids, is in the form's /Fields too
    widget = _page_widget(writer)
    field = widget["/Parent"].get_object() if "/Parent" in widget else widget
    outer = adapter.add_object(
        writer,
        DictionaryObject(
            {
                NameObject("/T"): TextStringObject("outer"),
                NameObject("/Kids"): ArrayObject([field.indirect_reference]),
            }
        ),
    )
    field[NameObject("/Parent")] = outer
    _form_fields(writer).append(outer)


@pytest.mark.parametrize(
    ("split", "change"),
    [
        (True, _with_copied_kid),
        (True, _with_other_owner),
        (True, _with_unlisted_parent),
        (False, _with_other_owner),
        (True, _with_kid_as_root),
        (True, _with_parent_as_root),
        (False, _with_parent_as_root),
    ],
)
def test_widget_not_kid_of_its_parent(sample_template_with_signature, split, change):
    # the form's fields must lead to the widget on the page, and only
    # through its own /Parent, before and after they are listed
    template = sample_template_with_signature
    if split:
        template = with_split_widgets(template, "signature", 1)
    error = _error(_edit_with_pypdf(template, change), signature=_UNREAD_ID)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message("signature", ONE_PATH)


def test_root_listed_twice(sample_template_with_signature):
    # a root that the form's /Fields lists twice is listed once, and signed
    template = edit_pdf(
        sample_template_with_signature,
        lambda pdf: pdf.Root.AcroForm.Fields.append(pdf.Root.AcroForm.Fields[0]),
    )
    signed = _sign(template)

    _assert_signed(signed, PdfWrapper(template).read())
    with Pdf.open(BytesIO(signed)) as pdf:
        assert len(pdf.Root.AcroForm.Fields) == 1


@pytest.mark.parametrize("change", [_with_copied_kid, _with_kid_as_root])
def test_widget_not_kid_after_listing(
    monkeypatch, sample_template_with_signature, change
):
    # listing the fields mustn't leave the widget outside its field's /Kids,
    # or list it as a root
    template = with_split_widgets(sample_template_with_signature, "signature", 1)

    def listed(writer):
        sync_writer_fields(writer)
        change(writer)
        return True

    monkeypatch.setattr(sign, "sync_writer_fields", listed)
    error = _error(template)

    assert str(error) == _message("signature", ONE_PATH)


@pytest.mark.parametrize(("field", "widget"), [(1, 0), (1, None), (0, 1)])
def test_read_only_separate_widget(sample_template_with_signature, field, widget):
    # a field is read-only by its own flags, whatever its widget's /Ff says,
    # and by its widget's, which qpdf and MuPDF read first, though PyPDFForm
    # reads the field's; this is checked before the digital ID is read
    def change(pdf):
        parent = get_field(pdf, "signature")
        parent.Ff = field
        if widget is not None:
            parent.Kids[0].Ff = widget

    template = edit_pdf(
        with_split_widgets(sample_template_with_signature, "signature", 1), change
    )
    error = _error(template, signature=_UNREAD_ID)

    assert_error_category(error, InvalidOperationError, ValueError)
    assert str(error) == _message("signature", "the field is read-only.")


def _with_page_entry(key, value):
    # sets an entry of the first page
    def change(pdf):
        if value is None:
            del pdf.pages[0].obj[key]
        else:
            pdf.pages[0].obj[key] = value

    return change


OUTSIDE = "its widget is outside what its page shows (/MediaBox and /CropBox)."


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_with_page_entry("/CropBox", Array([0, 0, 595, 600])), OUTSIDE),
        (_with_page_entry("/CropBox", Array([320, 0, 595, 842])), OUTSIDE),
        (_with_page_entry("/MediaBox", Array([0, 0, 595, 688])), OUTSIDE),
        (_with_rect([-300, 700, -100, 750]), OUTSIDE),
        (
            _with_page_entry("/CropBox", Array([0, 0, 595])),
            "/CropBox isn't an array of four numbers.",
        ),
        (
            _with_page_entry("/MediaBox", None),
            "its page has no /MediaBox.",
        ),
    ],
)
def test_widget_outside_page(sample_template_with_signature, change, reason):
    # a widget that the page's crop or media box leaves out can't be seen
    error = _error(edit_pdf(sample_template_with_signature, change))

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message("signature", reason)


def test_widget_outside_inherited_crop_box(sample_template_with_signature):
    # a crop box that the page inherits from the page tree counts too
    crop = ArrayObject([NumberObject(each) for each in (0, 0, 595, 600)])
    template = _with_inherited_page_entry(
        sample_template_with_signature, "/CropBox", crop
    )
    error = _error(template)

    assert str(error) == _message("signature", OUTSIDE)


@pytest.mark.parametrize(
    ("change", "clip"),
    [
        # the page shows the bottom 12 points of the widget, 212 by 77
        # points with a border 1 point wide
        (
            _with_page_entry("/CropBox", Array([0, 0, 595, 700])),
            [1.0, 1.0, 210.0, 11.0],
        ),
        (
            _with_page_entry("/CropBox", Array([595, 842, 0, 0])),
            [1.0, 1.0, 210.0, 75.0],
        ),
        (_with_rect([319.5, 765, 107.5, 688]), [1.0, 1.0, 210.0, 75.0]),
        # the left 95 points of a widget 200 points wide
        (_with_rect([500, 700, 700, 750]), [1.0, 1.0, 94.0, 48.0]),
    ],
)
def test_widget_partly_on_page(sample_template_with_signature, change, clip):
    # a widget that the page shows part of, with boxes in any corner order,
    # is signed, and its text is inside its border in that part
    template = edit_pdf(sample_template_with_signature, change)
    signed = _sign(template)

    _assert_signed(signed, template)
    _assert_text_in(signed, clip)


@pytest.mark.parametrize(
    ("rotation", "clip"),
    [
        (0, [1.0, 1.0, 91.5, 75.0]),
        (90, [1.0, 119.5, 75.0, 91.5]),
        (180, [119.5, 1.0, 91.5, 75.0]),
        (270, [1.0, 1.0, 75.0, 91.5]),
    ],
)
def test_turned_widget_partly_on_page(sample_template_with_signature, rotation, clip):
    # the page shows the left 92.5 points of the widget, which are the top,
    # the right or the bottom of its appearance when it is turned by 90, 180
    # or 270 degrees
    template = with_field_entry(
        sample_template_with_signature,
        "signature",
        "/MK",
        Dictionary(BC=Array([0, 0, 0]), R=rotation),
    )
    template = edit_pdf(template, _with_page_entry("/CropBox", Array([0, 0, 200, 842])))
    signed = _sign(template)

    _assert_signed(signed, template)
    _assert_text_in(signed, clip)


@pytest.mark.parametrize(
    ("crop", "border", "rotation"),
    [
        # the bottom or the left half point of the widget, under its border
        ([0, 0, 595, 688.5], None, None),
        ([0, 0, 108, 842], None, None),
        # the bottom 7 points, under an underline 10 points wide
        ([0, 0, 595, 695], Dictionary(W=10, S=Name.U), None),
        # the right 9.5 points, which are the bottom of the appearance when
        # it is turned by 90 degrees
        ([310, 0, 595, 842], Dictionary(W=10, S=Name.U), 90),
    ],
)
def test_page_shows_only_border(sample_template_with_signature, crop, border, rotation):
    # a widget whose page shows only its border can't show the signature;
    # this is checked before the digital ID is read
    characteristics = Dictionary(BC=Array([0, 0, 0]))
    if rotation is not None:
        characteristics.R = rotation
    template = with_field_entry(
        sample_template_with_signature, "signature", "/MK", characteristics
    )
    if border is not None:
        template = with_field_entry(template, "signature", "/BS", border)
    template = edit_pdf(template, _with_page_entry("/CropBox", Array(crop)))
    error = _error(template, signature=_UNREAD_ID)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message("signature", NO_ROOM_SHOWN)


def test_underline_beside_crop(sample_template_with_signature):
    # unturned, the right 9.5 points of the widget are beside its underline,
    # so the text is clipped to them, above the underline
    template = with_field_entry(
        sample_template_with_signature,
        "signature",
        "/BS",
        Dictionary(W=10, S=Name.U),
    )
    template = edit_pdf(
        template, _with_page_entry("/CropBox", Array([310, 0, 595, 842]))
    )
    signed = _sign(template)

    _assert_signed(signed, template)
    assert _clip(signed) == ("re", [202.5, 10.0, 9.5, 67.0])


def _with_top_widget(rotate, flags):
    # the widget is at the top of the page, which shows all of it, without a
    # border color, with these flags, on a page with this /Rotate, or none
    # for None
    def change(pdf):
        if rotate is not None:
            pdf.pages[0].obj.Rotate = rotate
        widget = get_field(pdf, "signature")
        widget.Rect = Array([100, 765, 312, 842])
        widget.F = flags
        widget.MK = Dictionary()

    return change


@pytest.mark.parametrize(
    ("flags", "rotate", "reason"),
    [
        (4 | 8, None, NO_ZOOM),
        (4 | 16, None, NO_ROTATE),
        (4 | 16, 90, NO_ROTATE),
        (4 | 8 | 16, None, NO_ZOOM),
    ],
    ids=["no_zoom", "no_rotate", "no_rotate_turned", "both"],
)
def test_view_dependent_widget(sample_template_with_signature, flags, rotate, reason):
    # from the upper left corner of its rectangle, a viewer that honors
    # NoZoom draws the widget the same size on screen at every zoom, and
    # one that honors NoRotate keeps it upright when the page or the view
    # is turned, so its text may leave what the page shows; this holds
    # even when the page shows all of the widget and isn't turned, and is
    # checked before the digital ID is read
    template = edit_pdf(sample_template_with_signature, _with_top_widget(rotate, flags))
    error = _error(template, signature=_UNREAD_ID)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message("signature", reason)


def test_turning_widget(sample_template_with_signature):
    # a widget without NoRotate turns with its page, so it is drawn over its
    # rectangle on a turned page
    template = edit_pdf(sample_template_with_signature, _with_top_widget(90, 4))
    signed = _sign(template)

    _assert_signed(signed, template)
    with Pdf.open(BytesIO(signed)) as pdf:
        assert 4 | LOCKED == get_field(pdf, "signature").F


def test_parent_cycle(sample_template_with_signature):
    template = with_parent_cycle(sample_template_with_signature, "signature", True)
    error = _error(template)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message(
        "signature", "the field's parent fields form a cycle."
    )


def test_inherited_value(sample_template_with_signature):
    # a value that the field inherits from a parent without a type is a
    # signature, as one of its own is
    template = with_value_above(sample_template_with_signature, ["signature"], "x")
    error = _error(template, "outer.signature", use_full_widget_name=True)

    assert_error_category(error, InvalidOperationError, ValueError)
    assert str(error) == _message(
        "outer.signature", "field 'outer.signature' already has a signature."
    )


def test_optional_content(sample_template_with_signature):
    # optional content can hide the widget, even when it is on
    template = with_optional_widget(
        sample_template_with_signature, "signature", shown_group
    )
    error = _error(template)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message(
        "signature",
        "its widget is in optional content (/OC), which can hide it.",
    )


def test_widget_without_page(sample_template_with_signature):
    # a widget that names no page is signed
    def change(pdf):
        del get_field(pdf, "signature")["/P"]

    template = edit_pdf(sample_template_with_signature, change)

    _assert_signed(_sign(template), template)


# Checking the document
def test_encrypted(sample_template_with_signature):
    error = _error(with_encryption(sample_template_with_signature))

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message("signature", "the PDF is encrypted.")


def test_xfa(sample_template_with_signature):
    template = edit_pdf(
        sample_template_with_signature,
        lambda pdf: pdf.Root.AcroForm.__setitem__(
            "/XFA", pdf.make_stream(b"<xdp:xdp/>")
        ),
    )
    error = _error(template)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message("signature", "the PDF has an XFA form.")


def test_usage_rights(sample_template_with_signature):
    error = _error(with_signature(sample_template_with_signature))

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message(
        "signature", "the PDF has certification or usage rights (/Perms)."
    )


@pytest.mark.parametrize("key", ["Signature17", "Signature19"])
def test_earlier_signature(sample_template_with_full_key, key):
    # a PDF that PyPDFForm signed has a signature, whichever field is next
    signed = _sign(sample_template_with_full_key, "Signature17")
    error = _error(signed, key)

    assert_error_category(error, InvalidOperationError, ValueError)
    assert str(error) == _message(key, "field 'Signature17' already has a signature.")


def _with_signed_root(value, field_type):
    # adds a root field "old" without a widget, with this value and type
    def change(pdf):
        entries = {"/T": String("old"), "/V": value(pdf)}
        if field_type is not None:
            entries["/FT"] = field_type
        pdf.Root.AcroForm.Fields.append(pdf.make_indirect(Dictionary(entries)))

    return change


@pytest.mark.parametrize(
    ("value", "field_type"),
    [
        (lambda pdf: String("x"), Name.Sig),
        (lambda pdf: Dictionary(Type=Name.Sig), None),
        (lambda pdf: Dictionary(Type=Name("/DocTimeStamp")), None),
        (lambda pdf: Dictionary(ByteRange=Array([0, 1, 2, 3])), Name.Tx),
        (lambda pdf: pdf.make_indirect(Dictionary(Contents=String("x"))), None),
    ],
)
def test_earlier_signature_without_widget(
    sample_template_with_signature, value, field_type
):
    # a field without a widget whose value is, or looks like, a signature
    template = edit_pdf(
        sample_template_with_signature, _with_signed_root(value, field_type)
    )
    error = _error(template)

    assert_error_category(error, InvalidOperationError, ValueError)
    assert str(error) == _message("signature", "field 'old' already has a signature.")


@pytest.mark.parametrize("flags", [1, 3])
def test_flags_alone_are_no_signature(sample_template_with_signature, flags):
    # signature flags alone don't make a PDF signed
    template = with_form_entry(sample_template_with_signature, "/SigFlags", flags)

    _assert_signed(_sign(template), template)


# Finding the field again
def test_field_moved_when_listed(monkeypatch, sample_template_with_signature):
    # the field must be where it was after the fields are listed
    def listed(writer):
        sync_writer_fields(writer)
        page = writer.pages[0]
        note = adapter.add_object(
            writer,
            DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Annot"),
                    NameObject("/Subtype"): NameObject("/Text"),
                    NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),
                }
            ),
        )
        page[NameObject("/Annots")] = ArrayObject([note, *page["/Annots"]])
        return True

    monkeypatch.setattr(sign, "sync_writer_fields", listed)
    error = _error(sample_template_with_signature)

    assert_error_category(error, UnsupportedFeatureError, ValueError)
    assert str(error) == _message(
        "signature", "the field changed when the form's fields were listed."
    )


def test_field_unlisted_when_listed(monkeypatch, sample_template_with_signature):
    # and listed in the form
    def listed(writer):
        form = adapter.get_dictionary(writer.root_object, "/AcroForm")
        assert form is not None
        form[NameObject("/Fields")] = ArrayObject()
        return True

    monkeypatch.setattr(sign, "sync_writer_fields", listed)
    error = _error(sample_template_with_signature)

    assert str(error) == _message(
        "signature", "the field changed when the form's fields were listed."
    )


# Writing and signing
def test_decoy_text(sample_template_with_signature):
    # a dictionary with a /ByteRange and a /Contents string, and a stream
    # with the text of both, before the signature dictionary, aren't taken
    # for it
    decoy = b"/ByteRange [0 0 0 0                              ] /Contents <0000>"
    with Pdf.open(BytesIO(sample_template_with_signature)) as pdf, BytesIO() as f:
        pdf.Root.Decoy = Dictionary(
            ByteRange=Array([0, 0, 0, 0]), Contents=String(b"\0" * 8)
        )
        pdf.Root.DecoyText = pdf.make_stream(decoy)
        pdf.save(f, compress_streams=False)
        template = f.getvalue()
    signed = _sign(template)

    _assert_signed(signed, template)
    assert signed.count(b"/ByteRange") == 3
    assert signed.index(decoy) < signed.rindex(b"/ByteRange")
    with Pdf.open(BytesIO(signed)) as pdf:
        assert list(pdf.Root.Decoy.ByteRange) == [0, 0, 0, 0]
        assert pdf.Root.DecoyText.read_bytes() == decoy


def _counting_writes(monkeypatch):
    # counts the PDFs that pypdf writes, in the modules that signing uses
    writes = []
    write_pdf = adapter.write_pdf

    def counted(writer):
        writes.append(writer)
        return write_pdf(writer)

    for module in (byte_range, output):
        monkeypatch.setattr(module, "write_pdf", counted)
    return writes


def _signer(kind):
    # a digital ID and the fingerprint of its certificate: Jane Roe's, an
    # RSA key of another size with its own certificate, or a signer that an
    # intermediate certificate authority issued, with the whole chain
    if kind == "chain":
        chain = make_signing_chain()
        key, certificate = chain["signer"]
        others = [chain["intermediate"][1], chain["root"][1]]
    else:
        key = make_key(size=kind)
        certificate = make_certificate(key, "Jane Roe")
        others = []
    return (
        DigitalSignature(make_digital_id(key, certificate, others)),
        get_certificate_fingerprint(certificate),
    )


@pytest.mark.parametrize("kind", [2048, 3072, 4096, "chain"])
def test_signs_with_room_reserved(monkeypatch, sample_template_with_signature, kind):
    # the room reserved fits the signature, so the PDF is written once,
    # for larger keys and chains too
    writes = _counting_writes(monkeypatch)
    signature, fingerprint = _signer(kind)
    template = sample_template_with_signature
    signed = _sign(template, signature=signature)

    assert len(writes) == 1
    assert_signature_widget(signed, template, "signature")
    assert_signed_field(signed, "signature", fingerprint)


@pytest.mark.parametrize("kind", [2048, 3072, 4096, "chain"])
def test_signature_size(kind):
    # the room is at least the signature, with at most 1 KiB to spare
    signature, _ = _signer(kind)
    with signature.load("signature") as identity:
        signed = identity.sign(b"data" * 1000, WHEN)

        assert len(signed) <= identity.signature_size <= len(signed) + 1024


def test_signature_larger_than_room(monkeypatch, sample_template_with_signature):
    # a signature larger than the room is signed again with room for it,
    # never cut off
    writes = _counting_writes(monkeypatch)

    def small(writer, signature, signing, size):
        del size
        return write_signed(writer, signature, signing, 16)

    monkeypatch.setattr(sign, "write_signed", small)
    template = sample_template_with_signature
    signed = _sign(template)

    assert len(writes) == 2
    _assert_signed(signed, template)


def test_signature_never_fits(sample_template_with_signature):
    # a signature that grows each time it is signed doesn't fit
    writer = adapter.field_writer(sample_template_with_signature)
    reference = add_signature(writer, {})
    sizes = iter([20, 40])

    with pytest.raises(OutputError) as error:
        write_signed(writer, reference, lambda data: b"\1" * next(sizes), 10)

    assert_error_category(error.value, OutputError, OSError)
    assert str(error.value) == (
        "Cannot sign the PDF: the signature doesn't fit the room reserved for it."
    )


def test_byte_range_too_large(monkeypatch, sample_template_with_signature):
    # a PDF whose numbers have more digits than the /ByteRange has room for
    monkeypatch.setattr(byte_range, "_DIGITS", 3)
    error = _error(sample_template_with_signature)

    assert_error_category(error, OutputError, OSError)
    assert str(error) == (
        "Cannot sign the PDF: it is too large for the numbers of its /ByteRange."
    )


def test_signature_dictionary_written_twice(sample_template_with_signature):
    # a placeholder that the writer writes twice can't be filled in
    writer = adapter.field_writer(sample_template_with_signature)
    reference = add_signature(writer, {})
    signature = reference.get_object()
    assert isinstance(signature, DictionaryObject)
    writer.root_object[NameObject("/Decoy")] = signature[ByteRange]

    with pytest.raises(OutputError) as error:
        write_signed(writer, reference, lambda data: b"\1", 10)

    assert str(error.value) == (
        "Cannot sign the PDF: the signature dictionary wasn't written once."
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda signed, template: template,
        lambda signed, template: with_trailing_bytes(signed, b"\n"),
        lambda signed, template: signed.replace(
            b"/ByteRange [0 ", b"/ByteRange [  ", 1
        ),
        lambda signed, template: signed.replace(b"/Contents <", b"/Contents (", 1),
    ],
)
def test_not_signed_when_read_back(monkeypatch, sample_template_with_signature, change):
    # a result that doesn't read back as signed in the field is an error
    def wrong(*args):
        return change(write_signed(*args), sample_template_with_signature)

    monkeypatch.setattr(sign, "write_signed", wrong)
    error = _error(sample_template_with_signature)

    assert_error_category(error, OutputError, OSError)
    assert str(error) == _message(
        "signature", "the signed PDF doesn't read back as signed."
    )


def _signature_length(signed):
    # how many bytes the CMS object at the start of the /Contents string takes
    pdf, _, value = _signature_value(signed)
    with pdf:
        contents = bytes(value.Contents)
    return 4 + int.from_bytes(contents[2:4], "big")


def _signing_time(signed):
    # the signing time of the signature, as get_signing_time gives it
    pdf, _, value = _signature_value(signed)
    with pdf:
        contents = bytes(value.Contents)
    return get_signing_time(contents[: _signature_length(signed)])


@pytest.mark.parametrize(
    "tamper",
    [
        lambda signed: signed.replace(b"%PDF-1.6", b"%PDF-1.7", 1),
        lambda signed: signed.replace(b"(Jane Roe)", b"(Jane Rox)", 1),
        lambda signed: with_flipped_contents_byte(
            signed, _signature_length(signed) - 9
        ),
        lambda signed: with_trailing_bytes(signed, b"%"),
        lambda signed: with_digest_algorithms(signed, ["md5"]),
        lambda signed: with_digest_algorithms(signed, ["sha1"]),
        lambda signed: with_digest_algorithms(signed, []),
    ],
)
def test_tampering_detected(sample_template_with_signature, tamper):
    # #2388's check finds a change before or in the signature, or bytes after
    # the end that it covers; it also finds digest algorithms that no
    # signature covers and that Poppler and OpenSSL reject, though the
    # signature is still intact (#2407)
    signed = _sign(sample_template_with_signature)
    tampered = tamper(signed)

    with pytest.raises(AssertionError):
        assert_signed_field(tampered, "signature", get_fingerprint("Jane Roe"))
