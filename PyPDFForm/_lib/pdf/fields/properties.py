"""
Read the properties a PDF stores for a widget: the maximum length, alignment
and text style of a text field, the choices of a dropdown, and a widget's
tooltip, rectangle and visibility.
"""

from typing import TYPE_CHECKING, Any, cast

from pypdf.generic import ArrayObject, DictionaryObject, NameObject

from ...backends.pypdf.adapter import get_array, get_entry
from ...core.constants import HIDDEN
from ...core.errors import UnsupportedFeatureValueError
from ...core.pdf_names import DA, TU, F, MaxLen, Opt, Q, Rect
from ...core.rules.sequences import Choice
from ...model.widgets.dropdown import DropdownOption
from ..default_appearance.reads import TextStyle, read_default_appearance
from .inheritance import get_inherited_value, resolve_inherited_entry
from .keys import get_widget_field

if TYPE_CHECKING:
    from pypdf.generic import NumberObject


def get_text_field_max_length(widget: DictionaryObject) -> int | None:
    """
    Extracts the maximum length of a text field from a widget dictionary.

    The maximum length (`/MaxLen`) is resolved from the widget and the fields
    along its `/Parent` chain, so the value of the widget or a lower field
    takes precedence over the ones above it. A `/Parent` cycle before it is
    found reads as no maximum length, and so does a value that
    `parse_max_length` rejects.

    Args:
        widget (DictionaryObject): The widget dictionary to extract the max length from.

    Returns:
        int | None: The maximum length of the text field, or None
            if the max length is not specified.
    """
    return parse_max_length(get_inherited_value(widget, MaxLen))


def get_text_field_alignment(widget: DictionaryObject) -> int | None:
    """
    Extracts the alignment (quadding) of a text field from a widget dictionary.

    The alignment (`/Q`) is resolved from the widget and the fields along its
    `/Parent` chain, so the value of the widget or a lower field takes
    precedence over the ones above it. The AcroForm's default isn't read, so
    None means that no field sets an alignment and the form's default
    applies. A `/Parent` cycle before it is found reads as no alignment, and
    so does a value that `parse_alignment` rejects.

    Args:
        widget (DictionaryObject): The widget dictionary to extract the alignment from.

    Returns:
        int | None: The alignment of the text field, or None if no field
            sets one.
    """
    return parse_alignment(get_inherited_value(widget, Q))


def get_text_field_style(
    widget: DictionaryObject, acroform: DictionaryObject | None
) -> TextStyle:
    """
    Reads the font, font size, and font color of a text field or dropdown.

    They are read from the default appearance (`/DA`) that a change to them
    edits: the widget's own, or else the one of the nearest field along its
    `/Parent` chain, or else the AcroForm's, which is the document's default,
    as `read_default_appearance` describes. A `/Parent` cycle before a `/DA`
    is found reads as no `/DA`, so a PDF with one can still be opened;
    changing the style of such a field raises instead.

    Args:
        widget (DictionaryObject): The widget dictionary.
        acroform (DictionaryObject | None): The AcroForm dictionary, or
            None when the PDF has none.

    Returns:
        TextStyle: The font, font size, and font color, each None when the
            `/DA` doesn't set it.
    """
    try:
        default_appearance = resolve_inherited_entry(widget, DA, acroform).value
    except ValueError:
        default_appearance = None

    return read_default_appearance(default_appearance)


def parse_max_length(value: Any) -> int | None:
    """
    Reads a resolved `/MaxLen` as a maximum length.

    The first `/MaxLen` found decides, as viewers such as Poppler use it, so a
    malformed one isn't skipped for a valid one above it: it means that the
    field has no maximum length.

    Args:
        value (Any): The resolved `/MaxLen`, or None.

    Returns:
        int | None: The maximum length, or None unless the value is a whole
            number of at least 1.
    """
    max_length = _get_whole_number(value)
    return max_length if max_length is not None and max_length >= 1 else None


def parse_alignment(value: Any) -> int | None:
    """
    Reads a resolved `/Q` as an alignment.

    The first `/Q` found decides, as viewers such as Poppler use it, so a
    malformed one isn't skipped for a valid one above it: it means that the
    field has no alignment.

    Args:
        value (Any): The resolved `/Q`, or None.

    Returns:
        int | None: The alignment, or None unless the value is a whole number
            from 0 (left) to 2 (right).
    """
    alignment = _get_whole_number(value)
    return alignment if alignment is not None and 0 <= alignment <= 2 else None


def _get_whole_number(value: Any) -> int | None:
    """
    Converts a PDF number with a whole value, such as `2` or `2.0`, to an int.

    Args:
        value (Any): The value to convert.

    Returns:
        int | None: The number, or None for any other value, such as a name,
            a string, or a number with a fraction.
    """
    # a PDF boolean is a BooleanObject, which isn't an int
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def get_dropdown_choices(widget: DictionaryObject) -> tuple[Choice, ...]:
    """
    Extracts the choices from a dropdown widget dictionary.

    This function extracts the choices from a dropdown widget dictionary. Each
    option is returned as a string when its displayed text and export value are
    equal, or as a `(display, export)` tuple when they differ. The options
    (`/Opt`) are resolved from the widget and the fields along its `/Parent`
    chain, as `resolve_inherited_entry` resolves them, without an AcroForm
    default, so an explicitly empty option array on the widget or a lower
    field is kept even when a field above it has options. Missing or null
    options, options that aren't an array, and a `/Parent` cycle before any
    are found produce an empty tuple.

    Args:
        widget (DictionaryObject): The widget dictionary to extract the choices from.

    Returns:
        tuple[Choice, ...]: The dropdown choices, or an empty
            tuple when none exist.
    """
    choices = get_inherited_value(widget, Opt)
    if not isinstance(choices, ArrayObject):
        return ()

    return tuple(DropdownOption.from_pdf(each).choice for each in choices)


def get_field_tooltip(widget: DictionaryObject) -> str | None:
    """
    Reads the tooltip (`/TU`) of the field a widget belongs to.

    The tooltip is the field's alternate name, which ISO 32000-1 doesn't let
    a field inherit, so it is read from the widget, as earlier versions wrote
    it there, and then from the field the widget belongs to, as
    `get_widget_field` describes, but never from a field above that. A
    missing, null, or empty tooltip is absent.

    Args:
        widget (DictionaryObject): The widget annotation dictionary.

    Returns:
        str | None: The tooltip, or None when neither sets one.
    """
    for node in (widget, get_widget_field(widget)):
        value = get_entry(node, TU)
        if value:
            return str(value)

    return None


def get_field_rect(annot: DictionaryObject) -> tuple[float, float, float, float]:
    """
    Retrieves the normalized rectangular bounding box of a field annotation.

    The PDF 'Rect' entry contains [llx, lly, urx, ury] (lower-left x, y, upper-right x, y).
    This function converts it to a normalized tuple of (x, y, width, height) in float format.

    Args:
        annot (DictionaryObject): The annotation dictionary containing the 'Rect' key.

    Returns:
        tuple: A tuple (x, y, width, height) representing the field's bounding box.

    Raises:
        UnsupportedFeatureValueError: If /Rect lacks four numeric coordinates.
    """
    rect = get_array(annot, Rect)
    if len(rect) < 4:
        msg = "Cannot read the field rectangle: /Rect must be an array of at least four numbers."
        raise UnsupportedFeatureValueError(msg)

    def coordinate(index: int) -> int | float:
        value = rect[index].get_object()
        if not isinstance(value, (int, float)):
            msg = f"Cannot read the field rectangle: /Rect[{index}] is not a number."
            raise UnsupportedFeatureValueError(msg)
        return value

    x, y = coordinate(0), coordinate(1)
    right, top = coordinate(2), coordinate(3)
    return float(x), float(y), float(abs(right - x)), float(abs(top - y))


def get_field_hidden(annot: DictionaryObject) -> bool:
    """
    Checks if a field annotation is hidden.

    This function inspects the 'F' (flags) entry of the annotation
    dictionary to determine if the Hidden flag is set.

    Args:
        annot (DictionaryObject): The annotation dictionary.

    Returns:
        bool: True if the field is hidden, False otherwise.
    """
    flags = cast("NumberObject", annot[NameObject(F)]) if F in annot else 0
    return bool(int(flags) & HIDDEN)
