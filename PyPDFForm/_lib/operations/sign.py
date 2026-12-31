"""
Sign signature fields of a PDF with digital IDs.

`sign_fields` signs empty signature fields of an unsigned, unencrypted PDF
form, each in a revision of its own, and `sign_field` signs one. Each key,
with or without its parents' names, names only its field. The PDF is checked
as it is given, before anything repairs it, as `check_document` in
`sign_checks.py` describes. Then the form's fields are listed and their
widgets repaired, as `PdfWrapper.read()` does by default, and the first field
is found again, given the appearance of a signature and a signature
dictionary as its value, and the PDF written, once unless the signature needs
more room than it reserved. Each other field is signed in a revision appended
to the PDF that the field before it gave (ISO 32000-1, 7.5.6), which holds
only its signature and the changes to its field and widget. A signature
covers every byte of its revision but itself, so nothing may rewrite it.
`PdfWrapper.fill` signs with `sign_fields`, after it checks the fields with
`check_signable` before it changes anything.
"""

from collections.abc import Sequence
from contextlib import ExitStack
from datetime import UTC, datetime
from functools import partial

from pypdf import PdfWriter
from pypdf.generic import (
    ByteStringObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
    TextStringObject,
)

from ..appearance.signature import format_utc_offset, show_signature
from ..backends.pypdf.adapter import (
    field_writer,
    get_array,
    get_changed_objects,
    get_dictionary,
    get_entry,
    get_entry_bytes,
    get_object_bytes,
    incremental_writer,
    read_pdf,
    reading_pdf,
)
from ..backends.pypdf.byte_range import add_signature, write_signed
from ..backends.signing import DigitalId
from ..core.constants import READ_ONLY
from ..core.errors import OutputOSError, UnsupportedFeatureValueError
from ..core.pdf_names import (
    AP,
    AS,
    AcroForm,
    Adobe_PPKLite,
    ByteRange,
    Contents,
    F,
    Ff,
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
from ..pdf.fields.graph import FieldGraph, WidgetOccurrence
from ..pdf.fields.inheritance import resolve_inherited_entry
from ..pdf.fields.types import parse_field_flags
from ..pdf.versions import get_newest_version, get_version
from .output import sync_writer_fields
from .sign_checks import (
    Target,
    check_appended,
    check_document,
    check_kids,
    find_target,
    get_flags,
    get_subject,
    get_visible,
    is_listed,
    locate,
)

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
            be signed, as described above, its entries can't be read, or
            signing it would change other entries of its field and widget
            than its value, appearance and flags, as `_add_signature`
            describes. It is also a `ValueError`.
        OutputError: If writing or signing the PDF fails, as `write_signed`
            describes, or the result doesn't read back as signed. It is also
            an `OSError`.
    """
    return sign_fields(pdf, [(key, signature)], use_full_widget_name, when, readonly)


def sign_fields(
    pdf: bytes,
    fields: Sequence[tuple[str, DigitalSignature]],
    use_full_widget_name: bool = False,
    when: datetime | None = None,
    readonly: bool = False,
) -> bytes:
    """
    Signs signature fields of a PDF with digital IDs, each in a revision of its own.

    Each field and the PDF are checked first, as `sign_field` describes, in
    the order given, and no two keys may name the same field, as
    `check_document` describes. Then each digital ID is loaded, each
    `DigitalSignature` once, though it signs several fields. The first field
    is signed as `sign_field` describes, and each other one in a revision
    appended to the PDF that the field before it gave, so the earlier
    signatures keep covering their revisions. Before a field is signed in a
    new revision, the PDF is checked again, as `check_appended` describes,
    and nothing else is repaired or rewritten. The revision holds only what
    signing the field changes: its widget's appearance and flags, its value,
    read-only with `readonly`, and its signature dictionary. Its signature
    covers the PDF up to its own end, and the result is read back to check
    that the earlier revisions are kept as they are. Each ID forgets its
    private key once the last field is signed, or signing fails, and no
    signed PDF is given unless every field is signed.

    Args:
        pdf (bytes): The PDF.
        fields (Sequence[tuple[str, DigitalSignature]]): The key of each
            signature field to sign and its digital ID, in the order to sign
            them, at least one.
        use_full_widget_name (bool): Whether the keys are the fields' fully
            qualified names. Defaults to False.
        when (datetime | None): The signing time of every signature, as
            `sign_field` describes, or None for the time each one is made.
            Defaults to None.
        readonly (bool): Whether to make each field read-only as it is
            signed, as `sign_field` describes. Defaults to False.

    Returns:
        bytes: The signed PDF.

    Raises:
        InvalidInputError: If a field can't be found or signed, or a digital
            ID can't be read, loaded or sign, as `sign_field` describes.
        InvalidOperationError: If a field can't be signed, as `sign_field`
            describes, or two keys name the same field. It is also a
            `ValueError`.
        UnsupportedFeatureError: If the PDF or a field can't be signed, as
            `sign_field` describes, the field moved since the PDF was
            checked, or signing it would change other objects than its field
            and widget, or other entries of them than its value, appearance
            and flags. It is also a `ValueError`.
        OutputError: If writing or signing the PDF fails, as `write_signed`
            describes, or the result doesn't read back as signed, with the
            earlier revisions as they were. It is also an `OSError`.
    """
    keys = [key for key, _ in fields]
    targets = check_document(pdf, keys, use_full_widget_name, True)
    with ExitStack() as loaded:
        identities: dict[int, DigitalId] = {}
        for key, signature in fields:
            if id(signature) not in identities:
                identities[id(signature)] = loaded.enter_context(signature.load(key))
        signed = _sign_first(
            pdf,
            keys[0],
            targets[0],
            identities[id(fields[0][1])],
            use_full_widget_name,
            when,
            readonly,
        )
        for index in range(1, len(fields)):
            signed = _sign_appended(
                signed,
                keys[index],
                targets[: index + 1],
                identities[id(fields[index][1])],
                use_full_widget_name,
                when,
                readonly,
            )
    return signed


def _sign_first(
    pdf: bytes,
    key: str,
    target: Target,
    identity: DigitalId,
    use_full_widget_name: bool,
    when: datetime | None,
    readonly: bool,
) -> bytes:
    """
    Signs the first field of a batch, as `sign_field` describes.

    Args:
        pdf (bytes): The PDF, which `check_document` checked.
        key (str): The key of the signature field.
        target (Target): Where its widget is.
        identity (DigitalId): The loaded digital ID.
        use_full_widget_name (bool): Whether `key` is a fully qualified name.
        when (datetime | None): The signing time, or None for now.
        readonly (bool): Whether to make the field read-only too.

    Returns:
        bytes: The signed PDF.

    Raises:
        UnsupportedFeatureError: If the field changed when the form's fields
            were listed, or it can't be signed. It is also a `ValueError`.
        OutputError: If writing or signing the PDF fails, or the result
            doesn't read back as signed. It is also an `OSError`.
    """
    subject = get_subject(key)
    writer = field_writer(pdf)
    sync_writer_fields(writer)
    graph = FieldGraph.discover(writer)
    occurrence = find_target(graph, key, use_full_widget_name, subject)
    if locate(occurrence) != target or not is_listed(graph, occurrence):
        msg = f"{subject}: the field changed when the form's fields were listed."
        raise UnsupportedFeatureValueError(msg)
    check_kids(graph, occurrence, subject)
    reference, when = _add_signature(
        writer, occurrence, identity, when, readonly, subject
    )
    _set_signature_flags(writer)
    version = get_newest_version([get_version(pdf), _SIGNATURE_VERSION])
    writer.pdf_header = f"%PDF-{version}"
    # the CMS signing time is /M's, which the appearance shows
    signed = write_signed(
        writer, reference, partial(identity.sign, when=when), identity.signature_size
    )
    if not _reads_as_signed(signed, target):
        msg = f"{subject}: the signed PDF doesn't read back as signed."
        raise OutputOSError(msg)
    return signed


def _sign_appended(
    previous: bytes,
    key: str,
    targets: Sequence[Target],
    identity: DigitalId,
    use_full_widget_name: bool,
    when: datetime | None,
    readonly: bool,
) -> bytes:
    """
    Signs another field of a batch in a revision appended to the signed PDF.

    Args:
        previous (bytes): The PDF that signing the earlier fields gave.
        key (str): The key of the signature field.
        targets (Sequence[Target]): Where the widgets of the earlier fields
            are, followed by where this field's is.
        identity (DigitalId): The loaded digital ID.
        use_full_widget_name (bool): Whether `key` is a fully qualified name.
        when (datetime | None): The signing time, or None for now.
        readonly (bool): Whether to make the field read-only too.

    Returns:
        bytes: The PDF, with the revision.

    Raises:
        InvalidInputError: If the field can't be found, as `check_appended`
            describes.
        InvalidOperationError: If it can't be signed, as `check_appended`
            describes.
        UnsupportedFeatureError: If it can't be signed, as `check_appended`
            describes, or signing it would change other objects than its
            field and widget. It is also a `ValueError`.
        OutputError: If writing or signing the revision fails, or the result
            doesn't read back as signed, after `previous` as it is. It is
            also an `OSError`.
    """
    subject = get_subject(key)
    *earlier, target = targets
    writer = incremental_writer(previous)
    occurrence = check_appended(writer, key, target, earlier, use_full_widget_name)
    reference, when = _add_signature(
        writer, occurrence, identity, when, readonly, subject
    )
    own = {id(occurrence.widget.obj), id(occurrence.field.obj)}
    if any(id(each) not in own for each in get_changed_objects(writer)):
        msg = (
            f"{subject}: signing it would change other objects of the PDF than "
            "its field and widget."
        )
        raise UnsupportedFeatureValueError(msg)
    signed = write_signed(
        writer,
        reference,
        partial(identity.sign, when=when),
        identity.signature_size,
        previous,
    )
    if not signed.startswith(previous) or not _reads_as_signed(signed, target):
        msg = (
            f"{subject}: the signed PDF doesn't read back as signed after the "
            "earlier revisions."
        )
        raise OutputOSError(msg)
    return signed


def _add_signature(
    writer: PdfWriter,
    occurrence: WidgetOccurrence,
    identity: DigitalId,
    when: datetime | None,
    readonly: bool,
    subject: str,
) -> tuple[IndirectObject, datetime]:
    """
    Gives a signature field its appearance and a signature dictionary to fill in.

    The widget gets the appearance that `show_signature` gives, for the name
    of the ID's certificate and the signing time, with the text in the part
    of the widget that the page shows, and the Locked flag. With `readonly`,
    the field is made read-only in its own flags, with the bits it has or
    inherits, and so is a separate widget that has field flags of its own,
    so PDF viewers and PyPDFForm both read the field as read-only. No field
    above it changes. The field's value becomes the signature
    dictionary, as `sign_field` describes, which `write_signed` fills in.
    Nothing else of the field and widget may change, which the signature
    would cover: `_check_entries` compares their entries with the ones they
    had.

    Args:
        writer (PdfWriter): The writer that signs.
        occurrence (WidgetOccurrence): The field's widget on its page.
        identity (DigitalId): The loaded digital ID.
        when (datetime | None): The signing time, or None for now. A time
            without a time zone is in the computer's.
        readonly (bool): Whether to make the field read-only.
        subject (str): What fails, for errors.

    Returns:
        tuple[IndirectObject, datetime]: The signature dictionary, and the
            signing time, to the second, with its time zone.

    Raises:
        UnsupportedFeatureError: If the widget's rectangle, its page's
            boundaries or its flags can't be read, or it has no room for the
            text, as `get_visible` describes, or signing it would change
            other entries of the field and widget, as `_check_entries`
            describes. It is also a `ValueError`.
    """
    widget = occurrence.widget.obj
    field = occurrence.field.obj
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
    if identity.name is not None:
        entries[Name] = TextStringObject(identity.name)
    # the field and widget, one dictionary when they are one
    own = {id(widget): widget, id(field): field}
    # their entries, with the changes that signing makes, without the
    # appearance
    expected = {key: get_entry_bytes(each) for key, each in own.items()}
    flags = get_flags(widget, subject) | _LOCKED
    for key in (AP, AS):
        expected[id(widget)].pop(key, None)
    expected[id(widget)][F] = get_object_bytes(NumberObject(flags))
    # with readonly, the field flags of the field, which PDF viewers read,
    # with the bits it has or inherits, and of a separate widget that has
    # flags of its own, which PyPDFForm reads first, with ReadOnly; a field
    # above the field never changes, since other fields can share it
    readonly_flags: dict[int, tuple[DictionaryObject, int]] = {}
    if readonly:
        inherited = resolve_inherited_entry(field, Ff, None).value
        readonly_flags[id(field)] = (field, parse_field_flags(inherited) | READ_ONLY)
        widget_flags = get_entry(widget, Ff)
        if widget is not field and widget_flags is not None:
            readonly_flags[id(widget)] = (
                widget,
                parse_field_flags(widget_flags) | READ_ONLY,
            )
    for key, (_, value) in readonly_flags.items():
        expected[key][Ff] = get_object_bytes(NumberObject(value))

    show_signature(writer, widget, identity.name, when, visible)
    widget[NameObject(F)] = NumberObject(flags)
    for each, value in readonly_flags.values():
        each[NameObject(Ff)] = NumberObject(value)
    reference = add_signature(writer, entries)
    field[NameObject(V)] = reference
    expected[id(field)][V] = get_object_bytes(reference)
    _check_entries(own, widget, expected, subject)
    return reference, when


def _check_entries(
    own: dict[int, DictionaryObject],
    widget: DictionaryObject,
    expected: dict[int, dict[str, bytes]],
    subject: str,
) -> None:
    """
    Checks that signing a field changed only the entries that it changes.

    Those are the field's value (`/V`), the widget's appearance (`/AP`),
    which `show_signature` replaces, its appearance state (`/AS`), which it
    removes, its flags (`/F`), with Locked added, and, with `readonly`, the
    field flags (`/Ff`) of the field and of a separate widget with flags of
    its own, with ReadOnly added. Every
    other entry keeps its bytes, as `get_entry_bytes`
    gives them, so no lock, seed value, action or flag that the checks before
    signing didn't see is signed.

    Args:
        own (dict[int, DictionaryObject]): The widget and its field, one
            dictionary when they are one, after signing, by their `id`.
        widget (DictionaryObject): The widget.
        expected (dict[int, dict[str, bytes]]): The entries that each of
            them should have, but the widget's `/AP`, by the `id` of the
            dictionary.
        subject (str): What fails, for errors.

    Raises:
        UnsupportedFeatureError: If an entry differs. It is also a
            `ValueError`.
    """
    for each in own.values():
        entries = get_entry_bytes(each)
        if each is widget:
            entries.pop(AP, None)
        if entries != expected[id(each)]:
            msg = (
                f"{subject}: signing it would change other entries of its field "
                "and widget than its value, appearance and flags."
            )
            raise UnsupportedFeatureValueError(msg)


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
