"""
Sign a signature field of a PDF with a digital ID.

`sign_field` signs one empty signature field of an unsigned, unencrypted
PDF form, whose key, with or without its parents' names, names only that
field. It checks the PDF as it is given, before anything repairs it. Then it
lists the form's fields and repairs their widgets, as `PdfWrapper.read()`
does by default, finds the field again, gives its widget the appearance of
a signature and its field a signature dictionary as its value, and writes
the PDF, once unless the signature needs more room than it reserved. The
signature covers every byte of the result but itself, so nothing may rewrite
the result. `PdfWrapper.fill` signs with it, after it checks the field
with `check_signable` before it changes anything.
"""

from datetime import UTC, datetime
from functools import partial

from pypdf import PdfWriter
from pypdf.generic import (
    ByteStringObject,
    NameObject,
    NumberObject,
    PdfObject,
    TextStringObject,
)

from ..appearance.signature import format_utc_offset, show_signature
from ..backends.pypdf.adapter import (
    field_writer,
    get_array,
    get_dictionary,
    get_entry,
    read_pdf,
    reading_pdf,
)
from ..backends.pypdf.byte_range import add_signature, write_signed
from ..core.errors import OutputOSError, UnsupportedFeatureValueError
from ..core.pdf_names import (
    AcroForm,
    Adobe_PPKLite,
    ByteRange,
    Contents,
    F,
    Filter,
    M,
    Name,
    Sig,
    SigFlags,
    SubFilter,
    V,
    adbe_pkcs7_detached,
)
from ..core.pdf_names import Type as PdfType
from ..model.digital_signature import DigitalSignature
from ..pdf.fields.graph import FieldGraph
from ..pdf.versions import get_newest_version, get_version
from .output import sync_writer_fields
from .sign_checks import (
    Target,
    check_document,
    check_kids,
    find_target,
    get_flags,
    get_visible,
    is_listed,
    locate,
)
from .style.fields import update_field_readonly

# the PDF version that signatures with SHA-256 need (ISO 32000-1, Table 257)
_SIGNATURE_VERSION = "1.6"
# the form's signature flags: SignaturesExist and AppendOnly
_SIGNATURE_FLAGS = 3
# the Locked annotation flag
_LOCKED = 1 << 7


def sign_field(
    pdf: bytes,
    key: str,
    signature: DigitalSignature,
    use_full_widget_name: bool = False,
    when: datetime | None = None,
    readonly: bool = False,
) -> bytes:
    """
    Signs a signature field of a PDF with a digital ID.

    The PDF must be unencrypted, without an XFA form, certification or usage
    rights (`/Perms`), and without a field whose value is a signature, as
    `find_signed_fields` finds them, whatever middleware it has, so the
    field to sign has no value, its own or inherited. The key
    must name one field, of type `/Sig`, its own and its widget's, that
    isn't read-only, by its own flags or
    its widget's, and has no lock (`/Lock`) or seed values (`/SV`), and
    whose parent fields don't form a cycle. The form's `/Fields` and `/Kids`
    must lead to its widget once, through its `/Parent` entries, as
    `check_kids` describes. The field must have one widget, which a page
    lists once and which names no other page (`/P`), with a rectangle with
    an area that overlaps what the page shows (its `/MediaBox` and
    `/CropBox`), whose border leaves room for text in that part, as
    `get_text_area` gives it, not hidden (Hidden or NoView), in optional
    content (`/OC`), kept the same size at every zoom (NoZoom) or kept
    upright (NoRotate). These are checked before the PDF is repaired and
    before the digital ID is read, and the `/Fields` and `/Kids` again once
    the fields are listed. The form must not ask PDF viewers to draw its
    fields (`/NeedAppearances` true), and each widget of a text field or
    dropdown with a value must have a normal appearance stream, as
    `find_drawn_by_viewers` describes, since the signature wouldn't cover
    what a viewer draws.

    The fields are then listed and their widgets repaired, as
    `sync_writer_fields` does in the writer that signs, and the field is
    found again. Its widget gets the appearance that `show_signature` gives,
    for the name of the ID's certificate and the signing time, with the text
    in the part of the widget that the page shows, and the Locked flag; its
    other flags stay. The field's value becomes an indirect signature
    dictionary with direct entries: `/Type /Sig`, `/Filter
    /Adobe.PPKLite`, `/SubFilter /adbe.pkcs7.detached`, the signing time as
    `/M`, the name as `/Name` when the certificate has one, and the
    `/ByteRange` and `/Contents` that `write_signed` fills in. The form gets
    both signature flags (`/SigFlags`), and the header the version of the
    given PDF, or 1.6, which signatures with SHA-256 need, when it is older.
    The catalog's `/Version` and `/Extensions` stay. The PDF is written and
    signed, as `write_signed` describes, and the CMS object holds the same
    signing time. The result is read back to check that the field's
    signature covers it.

    Args:
        pdf (bytes): The PDF.
        key (str): The key of the signature field.
        signature (DigitalSignature): The digital ID and its password.
        use_full_widget_name (bool): Whether `key` is the field's fully
            qualified name. Defaults to False.
        when (datetime | None): The signing time, which `/M`, the
            appearance and the signature show, or None for now. A time
            without a time zone is in the computer's. It is shown to the
            second. Defaults to None.
        readonly (bool): Whether to make the field read-only too, as filling
            with `readonly=True` makes the other fields. The field must still
            not be read-only in `pdf`. Defaults to False.

    Returns:
        bytes: The signed PDF.

    Raises:
        InvalidInputError: If no field has the key, it isn't a signature
            field, or the digital ID can't be read, loaded or sign, as
            `DigitalSignature.load` describes. It is also a `ValueError`, or
            the error that `DigitalSignature.load` describes.
        InvalidOperationError: If several fields have the key, the PDF
            already has a signature, which any value of the field is, the
            field is read-only, or PDF viewers would draw fields themselves,
            as described above, which is an `AppearancesNeededError` that
            names the fields. It is also a `ValueError`.
        UnsupportedFeatureError: If the PDF or the field is one that can't
            be signed, as described above, or its entries can't be read. It
            is also a `ValueError`.
        OutputError: If writing or signing the PDF fails, as `write_signed`
            describes, or the result doesn't read back as signed. It is also
            an `OSError`.
    """
    subject = f"Cannot sign signature field '{key}'"
    target = check_document(pdf, key, use_full_widget_name, subject, True)
    writer = field_writer(pdf)
    sync_writer_fields(writer)
    graph = FieldGraph.discover(writer)
    occurrence = find_target(graph, key, use_full_widget_name, subject)
    if locate(occurrence) != target or not is_listed(graph, occurrence):
        msg = f"{subject}: the field changed when the form's fields were listed."
        raise UnsupportedFeatureValueError(msg)
    check_kids(graph, occurrence, subject)
    widget = occurrence.widget.obj
    visible = get_visible(widget, writer.pages[occurrence.page - 1], subject)

    if when is None:
        # now, in the computer's time zone
        when = datetime.now(UTC).astimezone()
    elif when.tzinfo is None:
        when = when.astimezone()
    when = when.replace(microsecond=0)
    entries: dict[str, PdfObject] = {
        PdfType: NameObject(Sig),
        Filter: NameObject(Adobe_PPKLite),
        SubFilter: NameObject(adbe_pkcs7_detached),
        M: TextStringObject(_format_pdf_date(when)),
    }
    with signature.load(key) as identity:
        if identity.name is not None:
            entries[Name] = TextStringObject(identity.name)
        show_signature(writer, widget, identity.name, when, visible)
        widget[NameObject(F)] = NumberObject(get_flags(widget, subject) | _LOCKED)
        if readonly:
            update_field_readonly(widget, True)
        reference = add_signature(writer, entries)
        occurrence.field.obj[NameObject(V)] = reference
        _set_signature_flags(writer)
        version = get_newest_version([get_version(pdf), _SIGNATURE_VERSION])
        writer.pdf_header = f"%PDF-{version}"
        # the CMS signing time is /M's, which the appearance shows
        signed = write_signed(
            writer,
            reference,
            partial(identity.sign, when=when),
            identity.signature_size,
        )

    if not _reads_as_signed(signed, target):
        msg = f"{subject}: the signed PDF doesn't read back as signed."
        raise OutputOSError(msg)
    return signed


def _format_pdf_date(when: datetime) -> str:
    """Writes a time, with its time zone, as a PDF date: `D:20261228140509-06'00'`."""
    offset = format_utc_offset(when, "'", "'")
    return f"D:{when:%Y%m%d%H%M%S}{offset}"


def _set_signature_flags(writer: PdfWriter) -> None:
    """
    Sets the form's `/SigFlags` to say that it has signatures and is append-only.

    The other flags are kept, and a PDF without a form gets none.

    Args:
        writer (PdfWriter): The PDF to sign.
    """
    form = get_dictionary(writer.root_object, AcroForm)
    if form is not None:
        flags = get_entry(form, SigFlags)
        flags = flags if isinstance(flags, NumberObject) else 0
        form[NameObject(SigFlags)] = NumberObject(flags | _SIGNATURE_FLAGS)


@reading_pdf()
def _reads_as_signed(signed: bytes, target: Target) -> bool:
    """
    Checks that a signed PDF reads back as signed in a field.

    Args:
        signed (bytes): The signed PDF.
        target (Target): Where the field's widget is.

    Returns:
        bool: True if the field there has a signature dictionary whose
            `/ByteRange` starts at 0, ends at the end of the PDF and skips
            exactly a hexadecimal string that is its `/Contents`.
    """
    graph = FieldGraph.discover(read_pdf(signed))
    occurrence = next(
        (each for each in graph.widgets if locate(each) == target),
        None,
    )
    value = get_dictionary(occurrence.field.obj, V) if occurrence else None
    if value is None:
        return False
    numbers = [each.get_object() for each in get_array(value, ByteRange)]
    contents = get_entry(value, Contents)
    if (
        len(numbers) != 4
        or not all(isinstance(each, NumberObject) for each in numbers)
        or not isinstance(contents, (ByteStringObject, TextStringObject))
    ):
        return False
    start, before, resume, after = (int(each) for each in numbers)
    gap = signed[before:resume]
    return (
        start == 0
        and resume + after == len(signed)
        and gap[:1] == b"<"
        and gap[-1:] == b">"
        and bytes.fromhex(gap[1:-1].decode("ascii")) == contents.original_bytes
    )
