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
from typing import NamedTuple

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ByteStringObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
    TextStringObject,
)

from ..appearance.signature import format_utc_offset, get_text_area, show_signature
from ..appearance.widget_box import Box, has_area, intersect
from ..backends.pypdf.adapter import (
    field_writer,
    get_array,
    get_dictionary,
    get_entry,
    read_pdf,
    reading_pdf,
)
from ..backends.pypdf.byte_range import add_signature, write_signed
from ..core.constants import HIDDEN, READ_ONLY
from ..core.errors import (
    InvalidInputValueError,
    InvalidOperationValueError,
    OutputOSError,
    UnsupportedFeatureValueError,
    naming_field,
)
from ..core.pdf_names import (
    FT,
    OC,
    SV,
    XFA,
    AcroForm,
    Adobe_PPKLite,
    ByteRange,
    Contents,
    CropBox,
    F,
    Filter,
    Lock,
    M,
    MediaBox,
    Name,
    P,
    Parent,
    Perms,
    Rect,
    Sig,
    SigFlags,
    SubFilter,
    V,
    adbe_pkcs7_detached,
)
from ..core.pdf_names import Type as PdfType
from ..model.digital_signature import DigitalSignature
from ..model.widgets.signature import Signature
from ..pdf.fields.appearances import check_shown_by_viewers
from ..pdf.fields.graph import FieldGraph, WidgetOccurrence
from ..pdf.fields.inheritance import get_inherited_value
from ..pdf.fields.keys import get_widget_field, get_widget_key
from ..pdf.fields.properties import get_field_rect
from ..pdf.fields.signatures import find_signed_fields
from ..pdf.fields.types import check_field_flag, get_widget_type
from ..pdf.versions import get_newest_version, get_version
from .output import sync_writer_fields
from .style.fields import update_field_readonly

# the PDF version that signatures with SHA-256 need (ISO 32000-1, Table 257)
_SIGNATURE_VERSION = "1.6"
# the form's signature flags: SignaturesExist and AppendOnly
_SIGNATURE_FLAGS = 3
# annotation flag bits
_NO_ZOOM = 1 << 3
_NO_ROTATE = 1 << 4
_NO_VIEW = 1 << 5
_LOCKED = 1 << 7


class _Target(NamedTuple):
    """
    Where a signature field's widget is, to find it again in a rewritten PDF.

    Attributes:
        page (int): The one-based page number.
        annotation_index (int): The zero-based index in the page's `/Annots`.
        full_key (str): The field's fully qualified name.
    """

    page: int
    annotation_index: int
    full_key: str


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
    `_check_kids` describes. The field must have one widget, which a page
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
    target = _check_document(pdf, key, use_full_widget_name, subject, True)
    writer = field_writer(pdf)
    sync_writer_fields(writer)
    graph = FieldGraph.discover(writer)
    occurrence = _find_target(graph, key, use_full_widget_name, subject)
    if _locate(occurrence) != target or not _is_listed(graph, occurrence):
        msg = f"{subject}: the field changed when the form's fields were listed."
        raise UnsupportedFeatureValueError(msg)
    _check_kids(graph, occurrence, subject)
    widget = occurrence.widget.obj
    visible = _get_visible(widget, writer.pages[occurrence.page - 1], subject)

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
        widget[NameObject(F)] = NumberObject(_get_flags(widget, subject) | _LOCKED)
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


def check_signable(pdf: bytes, key: str, use_full_widget_name: bool = False) -> None:
    """
    Checks that `sign_field` could sign a field of a PDF, but for its appearances.

    Filling checks the field before it changes anything, as `sign_field`
    describes, except what filling and output can change: whether PDF
    viewers would draw fields themselves.

    Args:
        pdf (bytes): The PDF.
        key (str): The key of the signature field.
        use_full_widget_name (bool): Whether `key` is the field's fully
            qualified name. Defaults to False.

    Raises:
        InvalidInputError: If no field has the key, or it isn't a signature
            field, as `sign_field` describes.
        InvalidOperationError: If several fields have the key, the PDF
            already has a signature, or the field is read-only, as
            `sign_field` describes.
        UnsupportedFeatureError: If the PDF or the field can't be signed, as
            `sign_field` describes.
    """
    subject = f"Cannot sign signature field '{key}'"
    _check_document(pdf, key, use_full_widget_name, subject, False)


def _format_pdf_date(when: datetime) -> str:
    """Writes a time, with its time zone, as a PDF date: `D:20261228140509-06'00'`."""
    offset = format_utc_offset(when, "'", "'")
    return f"D:{when:%Y%m%d%H%M%S}{offset}"


@reading_pdf()
def _check_document(
    pdf: bytes,
    key: str,
    use_full_widget_name: bool,
    subject: str,
    appearances: bool,
) -> _Target:
    """
    Checks that a PDF can be signed in a field, as `sign_field` describes.

    Args:
        pdf (bytes): The PDF, as it is given.
        key (str): The key of the signature field.
        use_full_widget_name (bool): Whether `key` is a fully qualified name.
        subject (str): What fails, for errors.
        appearances (bool): Whether to check that PDF viewers wouldn't draw
            fields themselves, as `check_shown_by_viewers` describes.

    Returns:
        _Target: Where the field's widget is.

    Raises:
        InvalidInputError: If no field has the key, or it isn't a signature
            field. It is also a `ValueError`.
        InvalidOperationError: If several fields have the key, the PDF
            already has a signature, which any value of the field is, the
            field is read-only, or, with `appearances`, viewers would draw
            fields themselves. It is also a `ValueError`.
        UnsupportedFeatureError: If the PDF or the field can't be signed.
            It is also a `ValueError`.
    """
    reader = read_pdf(pdf)
    if reader.is_encrypted:
        msg = f"{subject}: the PDF is encrypted."
        raise UnsupportedFeatureValueError(msg)
    form = get_dictionary(reader.root_object, AcroForm)
    if form is not None and get_entry(form, XFA) is not None:
        msg = f"{subject}: the PDF has an XFA form."
        raise UnsupportedFeatureValueError(msg)
    if get_dictionary(reader.root_object, Perms):
        msg = f"{subject}: the PDF has certification or usage rights (/Perms)."
        raise UnsupportedFeatureValueError(msg)

    graph = FieldGraph.discover(reader)
    signed = find_signed_fields(graph)
    if signed:
        msg = f"{subject}: field '{signed[0].full_key}' already has a signature."
        raise InvalidOperationValueError(msg)
    occurrence = _find_target(graph, key, use_full_widget_name, subject)
    _check_field(graph, occurrence, subject)
    _check_widget(reader, occurrence, subject)
    if appearances:
        check_shown_by_viewers(reader.root_object, graph, use_full_widget_name, subject)
    return _locate(occurrence)


def _find_target(
    graph: FieldGraph, key: str, use_full_widget_name: bool, subject: str
) -> WidgetOccurrence:
    """
    Finds the widget of the one field that has a key.

    A field has the key when a widget of it on a page does, or, for a field
    without kids that no page lists, the field itself. Fields are told apart
    by identity, so two fields with the same name are two fields.

    Args:
        graph (FieldGraph): The graph of the PDF.
        key (str): The key.
        use_full_widget_name (bool): Whether `key` is a fully qualified name.
        subject (str): What fails, for errors.

    Returns:
        WidgetOccurrence: The field's widget on its page.

    Raises:
        InvalidInputError: If no field has the key. It is also a
            `ValueError`.
        InvalidOperationError: If several fields have it. It is also a
            `ValueError`.
        UnsupportedFeatureError: If the field has no widget on a page, or
            more than one widget. It is also a `ValueError`.
    """
    occurrences = [
        each
        for each in graph.widgets
        if get_widget_key(each.widget.obj, use_full_widget_name) == key
    ]
    fields = {id(each.field.obj): each.field for each in occurrences}
    on_pages = {id(each.widget.obj) for each in graph.widgets}
    for node in graph.nodes.values():
        if (
            not node.children
            and id(node.obj) not in on_pages
            and get_widget_key(node.obj, use_full_widget_name) == key
        ):
            field = get_widget_field(node.obj)
            fields.setdefault(id(field), graph.nodes[id(field)])

    if not fields:
        msg = f"{subject}: the PDF has no field with this key."
        raise InvalidInputValueError(msg)
    if len(fields) > 1:
        hint = "" if use_full_widget_name else " Use full names to tell them apart."
        msg = f"{subject}: {len(fields)} fields have this key.{hint}"
        raise InvalidOperationValueError(msg)
    (field,) = fields.values()
    if not occurrences:
        msg = f"{subject}: the field has no widget on a page."
        raise UnsupportedFeatureValueError(msg)
    occurrence = occurrences[0]
    kids = field.children if field is not occurrence.widget else ()
    if len(occurrences) > 1 or len(kids) > 1 or occurrence.widget.children:
        msg = f"{subject}: PyPDFForm signs a field with one widget, which a page lists once."
        raise UnsupportedFeatureValueError(msg)
    return occurrence


def _check_field(graph: FieldGraph, occurrence: WidgetOccurrence, subject: str) -> None:
    """
    Checks that a field can be signed, as `sign_field` describes.

    Args:
        graph (FieldGraph): The graph of the PDF.
        occurrence (WidgetOccurrence): The field's widget on its page.
        subject (str): What fails, for errors.

    Raises:
        InvalidInputError: If it isn't a signature field. It is also a
            `ValueError`.
        InvalidOperationError: If it is read-only. It is also a
            `ValueError`. A value, its own or inherited, is a signature, which
            the PDF is checked for first.
        UnsupportedFeatureError: If its parent fields form a cycle, its
            form's fields don't lead to its widget by one path, its widget's
            type isn't its own, it has a lock or seed values, or its
            flags can't be read. It is also a `ValueError`.
    """
    widget, field = occurrence.widget.obj, occurrence.field.obj
    if graph.last_in_lineage(occurrence.widget).parent is not None:
        msg = f"{subject}: the field's parent fields form a cycle."
        raise UnsupportedFeatureValueError(msg)
    _check_kids(graph, occurrence, subject)
    if get_widget_type(widget) is not Signature:
        msg = f"{subject}: the field isn't a signature field."
        raise InvalidInputValueError(msg)
    if get_inherited_value(field, FT) != Sig:
        msg = f"{subject}: the field's type isn't its widget's."
        raise UnsupportedFeatureValueError(msg)
    # a widget's own /Ff would hide the field's from check_field_flag
    with naming_field(subject):
        read_only = check_field_flag(widget, READ_ONLY) or check_field_flag(
            field, READ_ONLY
        )
    if read_only:
        msg = f"{subject}: the field is read-only."
        raise InvalidOperationValueError(msg)
    for entry, what in ((Lock, "a lock"), (SV, "seed values")):
        if any(get_entry(each, entry) is not None for each in (widget, field)):
            msg = f"{subject}: the field has {what} ({entry}), which PyPDFForm doesn't support."
            raise UnsupportedFeatureValueError(msg)


def _check_widget(
    reader: PdfReader, occurrence: WidgetOccurrence, subject: str
) -> None:
    """
    Checks that a signature field's widget can show a signature.

    Args:
        reader (PdfReader): The PDF.
        occurrence (WidgetOccurrence): The widget on its page.
        subject (str): What fails, for errors.

    Raises:
        UnsupportedFeatureError: If it names another page (`/P`), its flags,
            its rectangle or its page's boundaries can't be read, it is hidden,
            in optional content, kept the same size at every zoom (NoZoom) or
            kept upright (NoRotate), its rectangle has no area or none that
            the page shows, or its border leaves no room for text there, as
            `_get_visible` describes. It is also a `ValueError`.
    """
    widget = occurrence.widget.obj
    page_object = reader.pages[occurrence.page - 1]
    page = page_object.indirect_reference
    owner = widget.raw_get(P) if P in widget else None
    if get_entry(widget, P) is not None and not (
        isinstance(owner, IndirectObject)
        and page is not None
        and (owner.idnum, owner.generation) == (page.idnum, page.generation)
    ):
        msg = f"{subject}: its widget names another page (/P) than the one it is on."
        raise UnsupportedFeatureValueError(msg)
    flags = _get_flags(widget, subject)
    if flags & (HIDDEN | _NO_VIEW):
        msg = f"{subject}: its widget is hidden."
        raise UnsupportedFeatureValueError(msg)
    # a viewer that honors these flags draws such a widget from the upper
    # left corner of its rectangle: the same size on screen at every zoom
    # (NoZoom), or upright when the page or the view is turned (NoRotate);
    # so the part of it that the page shows, where the text goes, can depend
    # on how the page is viewed
    if flags & _NO_ZOOM:
        msg = (
            f"{subject}: its widget has the NoZoom flag, so the signature "
            "text may be clipped at other zoom levels."
        )
        raise UnsupportedFeatureValueError(msg)
    if flags & _NO_ROTATE:
        msg = (
            f"{subject}: its widget has the NoRotate flag, so the signature "
            "text may be clipped when the page or view is rotated."
        )
        raise UnsupportedFeatureValueError(msg)
    if get_entry(widget, OC) is not None:
        msg = f"{subject}: its widget is in optional content (/OC), which can hide it."
        raise UnsupportedFeatureValueError(msg)
    with naming_field(subject):
        _, _, width, height = get_field_rect(widget)
    if width <= 0 or height <= 0:
        msg = f"{subject}: its widget's rectangle has no area."
        raise UnsupportedFeatureValueError(msg)
    _get_visible(widget, page_object, subject)


def _get_visible(widget: DictionaryObject, page: DictionaryObject, subject: str) -> Box:
    """
    Gives the part of a widget that its page shows, which must have room for text.

    The signature's text goes in this part, inside the widget's border, as
    `get_text_area` gives it. So the text of a widget that the page shows
    only part of is in that part.

    Args:
        widget (DictionaryObject): The widget, whose rectangle has an area.
        page (DictionaryObject): Its page.
        subject (str): What fails, for errors.

    Returns:
        Box: The part, from the lower left corner of the widget's rectangle.

    Raises:
        UnsupportedFeatureError: If the rectangle or the page's boundaries
            can't be read, the page shows none of the rectangle, or the
            widget's border leaves no room for text, in the whole widget or
            in the part shown. It is also a `ValueError`.
    """
    rect = _read_box(widget, Rect, subject)
    part = intersect(rect, _get_shown(page, subject))
    if not has_area(part):
        msg = f"{subject}: its widget is outside what its page shows (/MediaBox and /CropBox)."
        raise UnsupportedFeatureValueError(msg)
    left, bottom = rect[0], rect[1]
    visible = (part[0] - left, part[1] - bottom, part[2] - left, part[3] - bottom)
    if not has_area(get_text_area(widget)):
        msg = f"{subject}: its widget's border leaves no room for the signature's text."
        raise UnsupportedFeatureValueError(msg)
    if not has_area(get_text_area(widget, visible)):
        msg = (
            f"{subject}: its widget's border leaves no room for the signature's "
            "text in what its page shows (/MediaBox and /CropBox)."
        )
        raise UnsupportedFeatureValueError(msg)
    return visible


def _check_kids(graph: FieldGraph, occurrence: WidgetOccurrence, subject: str) -> None:
    """
    Checks that the form's fields lead to a widget by one path.

    The widget and each field above it must be in the `/Kids` of its
    `/Parent` once, and in no other `/Kids`, and a root in none. Only the
    root may be in the form's `/Fields`, where listing the fields keeps it
    once. So the form's fields lead to the widget on the page, through its
    `/Parent` entries, and to no other.

    Args:
        graph (FieldGraph): The graph of the PDF, whose widget's parents
            don't form a cycle.
        occurrence (WidgetOccurrence): The widget on its page.
        subject (str): What fails, for errors.

    Raises:
        UnsupportedFeatureError: If they lead to it by another path too, or
            by none. It is also a `ValueError`.
    """
    for node in graph.lineage(occurrence.widget):
        listed = {
            key: parent.children.count(id(node.obj))
            for key, parent in graph.nodes.items()
            if id(node.obj) in parent.children
        }
        expected = {} if node.parent is None else {node.parent: 1}
        a_root = any(each is node for each in graph.roots)
        if listed != expected or (a_root and node.parent is not None):
            msg = (
                f"{subject}: the form's /Fields and /Kids must lead to its "
                "widget once, through its /Parent entries."
            )
            raise UnsupportedFeatureValueError(msg)


def _get_shown(page: DictionaryObject, subject: str) -> Box:
    """
    Gives the part of a page that viewers show: its media box, cropped.

    Both boxes can be inherited from the page tree. Without a crop box, the
    whole media box is shown.

    Args:
        page (DictionaryObject): The page.
        subject (str): What fails, for errors.

    Returns:
        Box: The part.

    Raises:
        UnsupportedFeatureError: If the page has no media box, or a box isn't
            four numbers. It is also a `ValueError`.
    """
    boxes = {}
    for key in (MediaBox, CropBox):
        owner = _find_inherited(page, key)
        boxes[key] = None if owner is None else _read_box(owner, key, subject)
    media, crop = boxes[MediaBox], boxes[CropBox]
    if media is None:
        msg = f"{subject}: its page has no /MediaBox."
        raise UnsupportedFeatureValueError(msg)
    return media if crop is None else intersect(media, crop)


def _find_inherited(page: DictionaryObject, key: str) -> DictionaryObject | None:
    """The page, or the node of the page tree above it, that has an entry."""
    node: DictionaryObject | None = page
    seen = set()
    while node is not None and id(node) not in seen:
        if get_entry(node, key) is not None:
            return node
        seen.add(id(node))
        node = get_dictionary(node, Parent)
    return None


def _read_box(obj: DictionaryObject, key: str, subject: str) -> Box:
    """
    Reads a rectangle, such as `/Rect` or `/MediaBox`, with its sides in order.

    Args:
        obj (DictionaryObject): The dictionary with the rectangle.
        key (str): Its key.
        subject (str): What fails, for errors.

    Returns:
        Box: The rectangle.

    Raises:
        UnsupportedFeatureError: If it doesn't start with four numbers. It
            is also a `ValueError`.
    """
    # like get_field_rect, numbers after the first four are left out
    numbers = [each.get_object() for each in get_array(obj, key)[:4]]
    if len(numbers) < 4 or not all(isinstance(each, (int, float)) for each in numbers):
        msg = f"{subject}: {key} isn't an array of four numbers."
        raise UnsupportedFeatureValueError(msg)
    x0, y0, x1, y1 = (float(each) for each in numbers)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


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


def _get_flags(widget: DictionaryObject, subject: str) -> int:
    """
    Reads a widget's annotation flags (`/F`).

    Args:
        widget (DictionaryObject): The widget annotation.
        subject (str): What fails, for errors.

    Returns:
        int: The flags, 0 when missing or null.

    Raises:
        UnsupportedFeatureError: If they aren't an integer. It is also a
            `ValueError`.
    """
    flags = get_entry(widget, F)
    if flags is None:
        return 0
    if not isinstance(flags, NumberObject):
        msg = f"{subject}: its widget's flags (/F) aren't an integer."
        raise UnsupportedFeatureValueError(msg)
    return int(flags)


def _locate(occurrence: WidgetOccurrence) -> _Target:
    """Where a widget is, and the fully qualified name of its field."""
    return _Target(
        occurrence.page, occurrence.annotation_index, occurrence.field.full_key
    )


def _is_listed(graph: FieldGraph, occurrence: WidgetOccurrence) -> bool:
    """Whether the form's `/Fields` lists the field above a widget."""
    root = graph.last_in_lineage(occurrence.widget)
    return any(each is root for each in graph.roots)


@reading_pdf()
def _reads_as_signed(signed: bytes, target: _Target) -> bool:
    """
    Checks that a signed PDF reads back as signed in a field.

    Args:
        signed (bytes): The signed PDF.
        target (_Target): Where the field's widget is.

    Returns:
        bool: True if the field there has a signature dictionary whose
            `/ByteRange` starts at 0, ends at the end of the PDF and skips
            exactly a hexadecimal string that is its `/Contents`.
    """
    graph = FieldGraph.discover(read_pdf(signed))
    occurrence = next(
        (each for each in graph.widgets if _locate(each) == target),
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
