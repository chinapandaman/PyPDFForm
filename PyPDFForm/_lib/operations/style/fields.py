"""
The widget property hooks that every field type has, such as its position,
size, tooltip, and flags, and the size of checkboxes and radio buttons, with
the helpers that the other hooks share.
"""

from collections.abc import Callable
from typing import Any, cast

from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from ...backends.pypdf.adapter import get_entry
from ...core.constants import HIDDEN, READ_ONLY, REQUIRED
from ...core.errors import InvalidOperationValueError, UnsupportedFeatureValueError
from ...core.pdf_names import TU, F, Ff, Rect
from ...pdf.fields.inheritance import resolve_inherited_entry
from ...pdf.fields.keys import get_widget_field
from ...pdf.fields.properties import get_field_tooltip
from ...pdf.fields.types import parse_field_flags


def update_field_flag(annot: DictionaryObject, flag: int, should_set: bool) -> None:
    """
    Sets or unsets a bit flag for a form field annotation.

    The field flags (`/Ff`) are resolved from the widget and the fields along
    its `/Parent` chain, so a widget's own flags take precedence. The flag
    is set or unset in the field the widget belongs to, as
    `get_widget_field` describes, which PDF viewers read, with the bits it
    has or inherits, so fields above it, which other fields can share, are
    not changed. A separate widget with flags of its own, which PyPDFForm
    reads first, gets the change too, with its own other bits. All other
    bits are preserved, and every change is worked out before any is made.
    Hooks change a PDF writer that is written only when every hook succeeds,
    so an error leaves the PDF unchanged.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        flag (int): The bit flag to set or unset.
        should_set (bool): True to set the flag, False to unset it.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before any flags are
            found, or the flags found aren't a number. For a separate widget
            with flags of its own, this holds for its field's flags too.
    """
    entry = resolve_inherited_entry(annot, Ff, None)
    changes = [(entry.target, parse_field_flags(entry.value))]
    field = get_widget_field(annot)
    if entry.target is annot and field is not annot:
        # the field's own or inherited bits, written to the field itself:
        # resolving from a field without a name targets the field above it
        inherited = resolve_inherited_entry(field, Ff, None).value
        changes.append((field, parse_field_flags(inherited)))
    for target, flags in changes:
        target[NameObject(Ff)] = NumberObject(
            flags | flag if should_set else flags & ~flag
        )


def remove_field_entry(
    annot: DictionaryObject, key: str, read: Callable[[DictionaryObject], Any]
) -> None:
    """
    Removes a field entry from a widget and its own field.

    The widget's own field is the field it belongs to, as `get_widget_field`
    describes. The entry is removed from the widget and that field, so the
    field no longer has it, even when it was stored on the parent of a widget.
    Fields above the widget's own field can be shared with other fields, so
    they are never changed. If the field still has a value afterwards, one of
    them supplies it, and an error is raised. Hooks change a PDF writer that
    is written only when every hook succeeds, so raising discards the removal.

    Args:
        annot (DictionaryObject): The widget annotation dictionary.
        key (str): The entry to remove, such as `/MaxLen`, `/Q`, or `/TU`.
        read (Callable[[DictionaryObject], Any]): Reads the field's value from
            the widget as its property does, such as `text._read_alignment`,
            None when it has none, raising `ValueError` for a `/Parent` cycle.

    Raises:
        ValueError: If a field above the widget's own field supplies a value,
            or the `/Parent` chain has a cycle before one is found.
    """
    for each in (annot, get_widget_field(annot)):
        each.pop(NameObject(key), None)

    try:
        value = read(annot)
    except ValueError as error:
        msg = f"Cannot remove {key}: the /Parent chain of the field has a cycle."
        raise UnsupportedFeatureValueError(msg) from error
    if value is not None:
        msg = f"Cannot remove {key}: a parent field shared with other fields sets it."
        raise InvalidOperationValueError(msg)


def _normalize_geometry_value(val: int | float) -> float:
    """
    Normalizes scalar geometry to a float before modifying an annotation.

    Values are validated when they are assigned to the widget, by its
    `PROPERTY_RULES`.

    Args:
        val (int | float): The coordinate or dimension to normalize.

    Returns:
        float: The normalized geometry value.
    """
    return float(val)


def update_check_radio_size(annot: DictionaryObject, val: int | float) -> None:
    """
    Updates the size of a check box or radio button annotation.

    This function modifies the Rect entry in the annotation dictionary to change
    the size of the check box or radio button. The lower-left corner stays fixed
    and the upper-right corner is moved to make the field square.

    Args:
        annot (DictionaryObject): The annotation dictionary for the check box or
            radio button.
        val (int | float): The new size (width and height) for the check box or radio button.
    """
    val = _normalize_geometry_value(val)
    rect = cast("ArrayObject", annot[Rect])
    # scale from bottom left
    new_rect = [
        rect[0],
        rect[1],
        FloatObject(rect[0] + val),
        FloatObject(rect[1] + val),
    ]
    annot[NameObject(Rect)] = ArrayObject(new_rect)


def update_field_readonly(annot: DictionaryObject, val: bool) -> None:
    """
    Sets or unsets the ReadOnly flag on a form field annotation,
    making it read-only or editable based on the `val` parameter.

    This function modifies the Ff (flags) entry of the field, as
    `update_field_flag` does, to set or unset the ReadOnly flag, preventing or
    allowing the user from interacting with the form field.

    Args:
        annot (DictionaryObject): The annotation dictionary.
        val (bool): True to make the field read-only, False to make it editable.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before any flags are
            found.
    """
    update_field_flag(annot, READ_ONLY, val)


def update_field_x(annot: DictionaryObject, val: int | float) -> None:
    """
    Updates the X-coordinate (horizontal position) of a form field annotation.

    This function modifies the 'Rect' entry of the annotation dictionary to change
    the left X-coordinate of the field and adjusts the right X-coordinate by the
    same delta to maintain the field's width. Integer and float inputs are
    normalized to floats before updating the rectangle.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (int | float): The new X-coordinate for the left edge of the field.
    """
    val = _normalize_geometry_value(val)
    rect = cast("ArrayObject", annot[Rect])
    diff = val - rect[0]
    rect[0] = FloatObject(val)
    rect[2] = FloatObject(rect[2] + diff)


def update_field_y(annot: DictionaryObject, val: int | float) -> None:
    """
    Updates the Y-coordinate (vertical position) of a form field annotation.

    This function modifies the 'Rect' entry of the annotation dictionary to change
    the bottom Y-coordinate of the field and adjusts the top Y-coordinate by the
    same delta to maintain the field's height. Integer and float inputs are
    normalized to floats before updating the rectangle.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (int | float): The new Y-coordinate for the bottom edge of the field.
    """
    val = _normalize_geometry_value(val)
    rect = cast("ArrayObject", annot[Rect])
    diff = val - rect[1]
    rect[1] = FloatObject(val)
    rect[3] = FloatObject(rect[3] + diff)


def update_field_width(annot: DictionaryObject, val: int | float) -> None:
    """
    Updates the width of a form field annotation.

    This function modifies the 'Rect' entry of the annotation dictionary to set
    the new width of the field, adjusting the rightmost coordinate while keeping
    the leftmost coordinate fixed. Integer and float inputs are normalized to
    floats before updating the rectangle.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (int | float): The new width of the field.
    """
    val = _normalize_geometry_value(val)
    rect = cast("ArrayObject", annot[Rect])
    rect[2] = FloatObject(rect[0] + val)


def update_field_height(annot: DictionaryObject, val: int | float) -> None:
    """
    Updates the height of a form field annotation.

    This function modifies the 'Rect' entry of the annotation dictionary to set
    the new height of the field, adjusting the topmost coordinate while keeping
    the bottommost coordinate fixed. Integer and float inputs are normalized to
    floats before updating the rectangle.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (int | float): The new height of the field.
    """
    val = _normalize_geometry_value(val)
    rect = cast("ArrayObject", annot[Rect])
    rect[3] = FloatObject(rect[1] + val)


def update_field_tooltip(annot: DictionaryObject, val: str | None) -> None:
    """
    Updates the tooltip (alternate field name) of a form field annotation.

    This function sets the 'TU' entry, which provides a text string that can be
    used as a tooltip for the field, on the widget when it has a tooltip of its
    own, which `get_field_tooltip` reads first, and otherwise on the field it
    belongs to, as `get_widget_field` describes. None or an empty string
    removes the tooltip from the annotation and its own field. A tooltip isn't inherited, as
    `get_field_tooltip` describes, so fields above the widget's own field are neither read nor
    changed.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (str | None): The new tooltip string for the field, or None to
            remove it.
    """
    if val:
        target = annot if get_entry(annot, TU) else get_widget_field(annot)
        target[NameObject(TU)] = TextStringObject(val)
    else:
        remove_field_entry(annot, TU, get_field_tooltip)


def update_field_required(annot: DictionaryObject, val: bool) -> None:
    """
    Updates the 'Required' flag of a form field annotation.

    This function modifies the Ff (flags) entry of the field, as
    `update_field_flag` does, to set or unset the 'Required' flag, making the
    field mandatory or optional.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (bool): True to set the field as required, False to make it optional.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before any flags are
            found.
    """
    update_field_flag(annot, REQUIRED, val)


def update_field_hidden(annot: DictionaryObject, val: bool) -> None:
    """
    Updates the 'Hidden' flag of a form field annotation.

    This function modifies the F entry in the annotation dictionary to set
    or unset the 'Hidden' flag, making the field invisible or visible.

    Args:
        annot (DictionaryObject): The annotation dictionary for the form field.
        val (bool): True to hide the field, False to make it visible.
    """
    annot[NameObject(F)] = NumberObject(
        int(annot.get(NameObject(F), 0)) | HIDDEN
        if val
        else int(annot.get(NameObject(F), 0)) & ~HIDDEN
    )
