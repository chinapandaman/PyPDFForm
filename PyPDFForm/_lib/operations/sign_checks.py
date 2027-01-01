"""
Check that a PDF can be signed in signature fields, before anything changes.

`check_document` checks the PDF as it is given, before anything repairs it,
and finds the fields to sign: empty signature fields of an unsigned,
unencrypted PDF form, each with a key that, with or without its parents'
names, names only that field, and one widget that a page shows. `sign_fields`
in `sign.py` signs them, and `PdfWrapper.fill` checks them with
`check_signable` before it changes anything. Before `sign_fields` signs a
field in a revision that it appends, `check_appended` checks the PDF that the
earlier fields' signatures gave.
"""

from collections.abc import Sequence
from typing import NamedTuple

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, IndirectObject, NumberObject

from ..appearance.signature import get_text_area
from ..appearance.widget_box import Box, has_area, intersect
from ..backends.pypdf.adapter import (
    get_array,
    get_dictionary,
    get_entry,
    read_pdf,
    reading_pdf,
)
from ..core.constants import HIDDEN, READ_ONLY
from ..core.errors import (
    InvalidInputValueError,
    InvalidOperationValueError,
    UnsupportedFeatureValueError,
    naming_field,
    quote_key,
)
from ..core.pdf_names import (
    FT,
    OC,
    SV,
    XFA,
    AcroForm,
    CropBox,
    F,
    Lock,
    MediaBox,
    P,
    Parent,
    Perms,
    Rect,
    Sig,
)
from ..model.widgets.signature import Signature
from ..pdf.fields.appearances import check_shown_by_viewers
from ..pdf.fields.graph import FieldGraph, WidgetOccurrence
from ..pdf.fields.inheritance import get_inherited_value
from ..pdf.fields.keys import get_widget_field, get_widget_key
from ..pdf.fields.properties import get_field_rect
from ..pdf.fields.signatures import find_signed_fields
from ..pdf.fields.types import check_field_or_widget_flag, get_widget_type

# annotation flag bits
_NO_ZOOM = 1 << 3
_NO_ROTATE = 1 << 4
_NO_VIEW = 1 << 5


class Target(NamedTuple):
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


def check_signable(
    pdf: bytes, keys: Sequence[str], use_full_widget_name: bool = False
) -> None:
    """
    Checks that `sign_fields` could sign fields of a PDF, but for their appearances.

    Filling checks the fields before it changes anything, as `sign_field`
    describes, except what filling and output can change: whether PDF
    viewers would draw fields themselves.

    Args:
        pdf (bytes): The PDF.
        keys (Sequence[str]): The keys of the signature fields, at least one.
        use_full_widget_name (bool): Whether the keys are the fields' fully
            qualified names. Defaults to False.

    Raises:
        InvalidInputError: If no field has a key, or it isn't a signature
            field, as `sign_field` describes.
        InvalidOperationError: If several fields have a key, two keys name
            the same field, the PDF already has a signature, or a field is
            read-only, as `check_document` describes.
        UnsupportedFeatureError: If the PDF or a field can't be signed, as
            `sign_field` describes.
    """
    check_document(pdf, keys, use_full_widget_name, False)


@reading_pdf()
def check_document(
    pdf: bytes,
    keys: Sequence[str],
    use_full_widget_name: bool,
    appearances: bool,
) -> list[Target]:
    """
    Checks that a PDF can be signed in fields, as `sign_field` describes.

    The PDF is checked once, and its errors name the first field. Then each
    field is found and checked, in order, and no two keys may name the same
    field. The appearances are checked last.

    Args:
        pdf (bytes): The PDF, as it is given.
        keys (Sequence[str]): The keys of the signature fields, at least one.
        use_full_widget_name (bool): Whether the keys are fully qualified
            names.
        appearances (bool): Whether to check that PDF viewers wouldn't draw
            fields themselves, as `check_shown_by_viewers` describes.

    Returns:
        list[Target]: Where each field's widget is, in the order of the keys.

    Raises:
        InvalidInputError: If no field has a key, or it isn't a signature
            field. It is also a `ValueError`.
        InvalidOperationError: If several fields have a key, two keys name
            the same field, the PDF already has a signature, which any value
            of a field is, a field is read-only, or, with `appearances`,
            viewers would draw fields themselves. It is also a `ValueError`.
        UnsupportedFeatureError: If the PDF or a field can't be signed. It
            is also a `ValueError`.
    """
    subject = get_subject(keys[0])
    reader = read_pdf(pdf)
    if reader.is_encrypted:
        msg = f"{subject}: the PDF is encrypted."
        raise UnsupportedFeatureValueError(msg)
    _check_restrictions(reader.root_object, subject)

    graph = FieldGraph.discover(reader)
    signed = find_signed_fields(graph)
    if signed:
        msg = (
            f"{subject}: field {quote_key(signed[0].full_key)} already has a signature."
        )
        raise InvalidOperationValueError(msg)
    occurrences = [
        _check_target(reader, graph, key, use_full_widget_name) for key in keys
    ]
    _check_distinct(keys, occurrences)
    if appearances:
        check_shown_by_viewers(reader.root_object, graph, use_full_widget_name, subject)
    return [locate(each) for each in occurrences]


def check_appended(
    writer: PdfWriter,
    key: str,
    target: Target,
    earlier: Sequence[Target],
    use_full_widget_name: bool,
) -> WidgetOccurrence:
    """
    Checks a PDF that a batch signed, before it signs another field in a new revision.

    The PDF is the one that signing the earlier fields of the batch gave, as
    `sign_fields` describes, opened to append a revision to. It must still
    have no XFA form or `/Perms`, and its only signatures must be those of
    the earlier fields, which `check_document` checked first. The field must
    be the one `check_document` found, at the same place, and is checked
    again, as `sign_field` describes.

    Args:
        writer (PdfWriter): The PDF, opened to append a revision to.
        key (str): The key of the signature field to sign.
        target (Target): Where its widget was when the batch began.
        earlier (Sequence[Target]): Where the widgets of the fields that the
            batch signed are.
        use_full_widget_name (bool): Whether `key` is a fully qualified name.

    Returns:
        WidgetOccurrence: The field's widget on its page.

    Raises:
        InvalidInputError: If no field has the key, or it isn't a signature
            field. It is also a `ValueError`.
        InvalidOperationError: If several fields have the key, a field that
            the batch didn't sign has a signature, which any value of the
            field is, or the field is read-only. It is also a `ValueError`.
        UnsupportedFeatureError: If the PDF or the field can't be signed, or
            the field moved. It is also a `ValueError`.
    """
    subject = get_subject(key)
    _check_restrictions(writer.root_object, subject)
    graph = FieldGraph.discover(writer)
    signers = [each for each in graph.widgets if locate(each) in earlier]
    allowed = {id(node.obj) for each in signers for node in (each.widget, each.field)}
    for node in find_signed_fields(graph):
        if id(node.obj) not in allowed:
            msg = (
                f"{subject}: field {quote_key(node.full_key)} already has a signature."
            )
            raise InvalidOperationValueError(msg)
    occurrence = _check_target(writer, graph, key, use_full_widget_name)
    if locate(occurrence) != target or not is_listed(graph, occurrence):
        msg = f"{subject}: the field changed when an earlier field was signed."
        raise UnsupportedFeatureValueError(msg)
    return occurrence


def get_subject(key: str) -> str:
    """What fails when a field can't be signed, for errors: `Cannot sign signature field 'key'`."""
    return f"Cannot sign signature field {quote_key(key)}"


def _check_restrictions(root: DictionaryObject, subject: str) -> None:
    """
    Checks that a PDF has no XFA form, certification or usage rights.

    Args:
        root (DictionaryObject): The PDF's catalog.
        subject (str): What fails, for errors.

    Raises:
        UnsupportedFeatureError: If it has an XFA form or `/Perms`. It is
            also a `ValueError`.
    """
    form = get_dictionary(root, AcroForm)
    if form is not None and get_entry(form, XFA) is not None:
        msg = f"{subject}: the PDF has an XFA form."
        raise UnsupportedFeatureValueError(msg)
    if get_dictionary(root, Perms):
        msg = f"{subject}: the PDF has certification or usage rights (/Perms)."
        raise UnsupportedFeatureValueError(msg)


def _check_target(
    pdf: PdfReader | PdfWriter, graph: FieldGraph, key: str, use_full_widget_name: bool
) -> WidgetOccurrence:
    """
    Finds the field that a key names and checks that it can be signed.

    Args:
        pdf (PdfReader | PdfWriter): The PDF.
        graph (FieldGraph): Its graph.
        key (str): The key of the signature field.
        use_full_widget_name (bool): Whether `key` is a fully qualified name.

    Returns:
        WidgetOccurrence: The field's widget on its page.

    Raises:
        InvalidInputError: If no field has the key, or it isn't a signature
            field, as `find_target` and `check_field` describe.
        InvalidOperationError: If several fields have the key, or the field
            is read-only, as `find_target` and `check_field` describe.
        UnsupportedFeatureError: If the field can't be signed, as
            `find_target`, `check_field` and `check_widget` describe.
    """
    subject = get_subject(key)
    occurrence = find_target(graph, key, use_full_widget_name, subject)
    check_field(graph, occurrence, subject)
    check_widget(pdf, occurrence, subject)
    return occurrence


def _check_distinct(keys: Sequence[str], occurrences: list[WidgetOccurrence]) -> None:
    """
    Checks that no two keys name the same field.

    Args:
        keys (Sequence[str]): The keys of the signature fields.
        occurrences (list[WidgetOccurrence]): The widget of each one's field,
            in the same order.

    Raises:
        InvalidOperationError: If two keys name the same field. It is also a
            `ValueError`.
    """
    # the first key of each field, by the field's identity
    seen: dict[int, str] = {}
    for key, occurrence in zip(keys, occurrences, strict=True):
        field = id(occurrence.field.obj)
        if field in seen:
            msg = (
                f"Cannot sign signature fields {quote_key(seen[field])} and {quote_key(key)} "
                "in one "
                "fill: both name the same field."
            )
            raise InvalidOperationValueError(msg)
        seen[field] = key


def find_target(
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


def check_field(graph: FieldGraph, occurrence: WidgetOccurrence, subject: str) -> None:
    """
    Checks that a field can be signed, as `sign_field` describes.

    Args:
        graph (FieldGraph): The graph of the PDF.
        occurrence (WidgetOccurrence): The field's widget on its page.
        subject (str): What fails, for errors.

    Raises:
        InvalidInputError: If it isn't a signature field. It is also a
            `ValueError`.
        InvalidOperationError: If it is read-only, by its field's flags or
            its widget's own, as `check_field_or_widget_flag` reads them. It
            is also a `ValueError`. A value, its own or inherited, is a
            signature, which the PDF is checked for first.
        UnsupportedFeatureError: If its parent fields form a cycle, its
            form's fields don't lead to its widget by one path, its widget's
            type isn't its own, it has a lock or seed values, or its
            flags can't be read. It is also a `ValueError`.
    """
    widget, field = occurrence.widget.obj, occurrence.field.obj
    if graph.last_in_lineage(occurrence.widget).parent is not None:
        msg = f"{subject}: the field's parent fields form a cycle."
        raise UnsupportedFeatureValueError(msg)
    check_kids(graph, occurrence, subject)
    if get_widget_type(widget) is not Signature:
        msg = f"{subject}: the field isn't a signature field."
        raise InvalidInputValueError(msg)
    if get_inherited_value(field, FT) != Sig:
        msg = f"{subject}: the field's type isn't its widget's."
        raise UnsupportedFeatureValueError(msg)
    # qpdf and MuPDF read a separate widget's own /Ff first
    with naming_field(subject):
        read_only = check_field_or_widget_flag(widget, READ_ONLY)
    if read_only:
        msg = f"{subject}: the field is read-only."
        raise InvalidOperationValueError(msg)
    for entry, what in ((Lock, "a lock"), (SV, "seed values")):
        if any(get_entry(each, entry) is not None for each in (widget, field)):
            msg = f"{subject}: the field has {what} ({entry}), which PyPDFForm doesn't support."
            raise UnsupportedFeatureValueError(msg)


def check_widget(
    pdf: PdfReader | PdfWriter, occurrence: WidgetOccurrence, subject: str
) -> None:
    """
    Checks that a signature field's widget can show a signature.

    Args:
        pdf (PdfReader | PdfWriter): The PDF.
        occurrence (WidgetOccurrence): The widget on its page.
        subject (str): What fails, for errors.

    Raises:
        UnsupportedFeatureError: If it names another page (`/P`), its flags,
            its rectangle or its page's boundaries can't be read, it is hidden,
            in optional content, kept the same size at every zoom (NoZoom) or
            kept upright (NoRotate), its rectangle has no area or none that
            the page shows, or its border leaves no room for text there, as
            `get_visible` describes. It is also a `ValueError`.
    """
    widget = occurrence.widget.obj
    page_object = pdf.pages[occurrence.page - 1]
    page = page_object.indirect_reference
    owner = widget.raw_get(P) if P in widget else None
    if get_entry(widget, P) is not None and not (
        isinstance(owner, IndirectObject)
        and page is not None
        and (owner.idnum, owner.generation) == (page.idnum, page.generation)
    ):
        msg = f"{subject}: its widget names another page (/P) than the one it is on."
        raise UnsupportedFeatureValueError(msg)
    flags = get_flags(widget, subject)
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
    get_visible(widget, page_object, subject)


def get_visible(widget: DictionaryObject, page: DictionaryObject, subject: str) -> Box:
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


def check_kids(graph: FieldGraph, occurrence: WidgetOccurrence, subject: str) -> None:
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


def get_flags(widget: DictionaryObject, subject: str) -> int:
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


def locate(occurrence: WidgetOccurrence) -> Target:
    """Where a widget is, and the fully qualified name of its field."""
    return Target(
        occurrence.page, occurrence.annotation_index, occurrence.field.full_key
    )


def is_listed(graph: FieldGraph, occurrence: WidgetOccurrence) -> bool:
    """Whether the form's `/Fields` lists the field above a widget."""
    root = graph.last_in_lineage(occurrence.widget)
    return any(each is root for each in graph.roots)
