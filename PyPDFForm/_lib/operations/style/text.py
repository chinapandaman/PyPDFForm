"""
The widget property hooks of text fields: font, font size and color, alignment,
multiline, combs, and max length. Dropdowns use the font hooks too.
"""

from collections.abc import Callable

from pypdf.generic import (
    ByteStringObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from ...core.constants import COMB, MULTILINE
from ...core.errors import InvalidInputValueError, UnsupportedFeatureValueError
from ...core.pdf_names import DA, MaxLen, Q
from ...model.widgets.base import FontChange
from ...pdf.default_appearance.edits import (
    change_font,
    change_font_color,
    change_font_size,
)
from ...pdf.default_appearance.reads import read_default_appearance
from ...pdf.fields.inheritance import resolve_inherited_entry
from ...pdf.fields.keys import get_widget_field
from ...pdf.fields.properties import parse_alignment, parse_max_length
from ...pdf.fields.types import check_field_flag
from .fields import remove_field_entry, update_field_flag


def _set_field_entry(annot: DictionaryObject, key: str, value: NumberObject) -> None:
    """
    Sets an inheritable field entry, such as `/Q`, for a widget.

    The entry is resolved from the widget and the fields along its `/Parent`
    chain, as `resolve_inherited_entry` describes, without an AcroForm
    default. The new value replaces the widget's own, and is otherwise
    written to the field the widget belongs to, as `get_widget_field`
    describes, so fields above it, which other fields can share, are not
    changed. Hooks
    change a PDF writer that is written only when every hook succeeds, so an
    error leaves the PDF unchanged.

    Args:
        annot (DictionaryObject): The widget annotation dictionary.
        key (str): The entry to set, such as `/MaxLen` or `/Q`.
        value (NumberObject): The new value.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before the entry is
            found.
    """
    resolve_inherited_entry(annot, key, None).target[NameObject(key)] = value


def _read_alignment(annot: DictionaryObject) -> int | None:
    """
    Reads the alignment of a widget's field, as `get_text_field_alignment`
    does, except that a `/Parent` cycle raises.

    Args:
        annot (DictionaryObject): The widget annotation dictionary.

    Returns:
        int | None: The alignment, or None if the field has none.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before `/Q` is found.
    """
    return parse_alignment(resolve_inherited_entry(annot, Q, None).value)


def _read_max_length(annot: DictionaryObject) -> int | None:
    """
    Reads the maximum length of a widget's field, as
    `get_text_field_max_length` does, except that a `/Parent` cycle raises.

    Args:
        annot (DictionaryObject): The widget annotation dictionary.

    Returns:
        int | None: The maximum length, or None if the field has none.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before `/MaxLen` is
            found.
    """
    return parse_max_length(resolve_inherited_entry(annot, MaxLen, None).value)


def _update_default_appearance(
    annot: DictionaryObject,
    acroform: DictionaryObject,
    change: Callable[[object], str | bytes],
) -> None:
    """
    Changes the default appearance (`/DA`) of a widget.

    The `/DA` is resolved from the widget, the fields along its `/Parent`
    chain, and then the AcroForm default, so a widget's own `/DA` takes
    precedence. The changed `/DA` replaces the widget's own, and is otherwise
    written to the field the widget belongs to, as `get_widget_field`
    describes, so fields above it, which other fields can share, and the
    AcroForm default are not changed. The change is computed before anything is
    written, and hooks change a PDF writer that is written only when every
    hook succeeds, so an error leaves the PDF unchanged.

    Args:
        annot (DictionaryObject): The widget annotation dictionary.
        acroform (DictionaryObject): The AcroForm dictionary, for its default.
        change (Callable[[object], str | bytes]): Returns the changed `/DA`
            for the resolved `/DA` value, such as `change_font_size`, as bytes
            when it was a byte string.

    Raises:
        ValueError: If no `/DA` is set, the `/Parent` chain has a cycle, or
            the `/DA` can't be changed, such as one without a `Tf` operator.
    """
    entry = resolve_inherited_entry(annot, DA, acroform)
    if entry.value is None:
        msg = "Cannot change /DA: neither the field nor the form sets one."
        raise UnsupportedFeatureValueError(msg)

    result = change(entry.value)
    entry.target[NameObject(DA)] = (
        ByteStringObject(result)
        if isinstance(result, bytes)
        else TextStringObject(result)
    )


def update_text_field_font(
    annot: DictionaryObject, val: str | FontChange, acroform: DictionaryObject
) -> None:
    """
    Updates the font of a text field annotation.

    This function changes the font of the field's default appearance (`/DA`),
    as `_update_default_appearance` describes. A name without a slash that is
    the font this annotation's `/DA` already uses, such as `Courier` in
    `Courier 12 Tf`, leaves the `/DA` unchanged, even when a registered font
    has that name. Otherwise, the font is the resource name of the registered
    font or font of the PDF with that name, which the wrapper looks up, or the
    name itself, which must then be a resource name starting with a slash "/".
    Each annotation is decided by its own `/DA`, as it is when the hook runs,
    so the widgets of a field, or an earlier change of the same font, can
    give different results.

    Args:
        annot (DictionaryObject): The annotation dictionary for the text field.
        val (str | FontChange): The new font, with the resource name the
            wrapper found for it, or a resource name starting with "/".
        acroform (DictionaryObject): The AcroForm dictionary, for its default.

    Raises:
        ValueError: If the font is neither the one this annotation uses, the
            name of a font with a resource name, nor a resource name starting
            with "/", or the `/DA` can't be resolved or has no `Tf` operator
            with a font and a numeric size.
    """
    change = val if isinstance(val, FontChange) else FontChange(val, None)
    if (
        not change.name.startswith("/")
        and read_default_appearance(
            resolve_inherited_entry(annot, DA, acroform).value
        ).font
        == change.name
    ):
        return

    font = change.resource if change.resource is not None else change.name
    if not font.startswith("/"):
        msg = (
            f"Cannot change the font: {font!r} is not a registered font, a font "
            "of the PDF, or a font resource name starting with '/'."
        )
        raise InvalidInputValueError(msg)
    _update_default_appearance(annot, acroform, lambda da: change_font(da, font))


def update_text_field_font_size(
    annot: DictionaryObject, val: float, acroform: DictionaryObject
) -> None:
    """
    Updates the font size of a text field annotation.

    This function changes the font size of the field's default appearance
    (`/DA`), as `_update_default_appearance` describes.

    Args:
        annot (DictionaryObject): The annotation dictionary for the text field.
        val (float): The new font size to use for the text field.
        acroform (DictionaryObject): The AcroForm dictionary, for its default.

    Raises:
        ValueError: If the `/DA` can't be resolved or has no `Tf` operator
            with a font and a numeric size.
    """
    _update_default_appearance(annot, acroform, lambda da: change_font_size(da, val))


def update_text_field_font_color(
    annot: DictionaryObject, val: tuple, acroform: DictionaryObject
) -> None:
    """
    Updates the font color of a text field annotation.

    This function changes the fill color of the field's default appearance
    (`/DA`) to an RGB color, as `_update_default_appearance` describes.

    Args:
        annot (DictionaryObject): The annotation dictionary for the text field.
        val (tuple): The new font color as an RGB tuple (e.g., (1, 0, 0) for red).
        acroform (DictionaryObject): The AcroForm dictionary, for its default.

    Raises:
        ValueError: If the `/DA` can't be resolved, or has a fill color
            operator without the numeric operands it takes.
    """
    _update_default_appearance(annot, acroform, lambda da: change_font_color(da, val))


def update_text_field_alignment(annot: DictionaryObject, val: int | None) -> None:
    """
    Updates the text alignment of a text field annotation.

    This function modifies the Q entry of the field, as `_set_field_entry`
    does, to change the text alignment of the text field. None removes the
    entry from the annotation and its own field, since the field's alignment
    is inheritable.

    Args:
        annot (DictionaryObject): The annotation dictionary for the text field.
        val (int | None): The new alignment value (0=Left, 1=Center, 2=Right),
            or None to remove it.

    Raises:
        ValueError: If None is given and a parent field shared with other
            fields sets the alignment, or the `/Parent` chain has a cycle.
    """
    if val is None:
        remove_field_entry(annot, Q, _read_alignment)
    else:
        _set_field_entry(annot, Q, NumberObject(val))


def update_text_field_multiline(annot: DictionaryObject, val: bool) -> None:
    """
    Updates the multiline property of a text field annotation.

    This function modifies the Ff (flags) entry of the field, as
    `update_field_flag` does, to enable or disable the multiline property of
    the text field. Disabling a field that is not multiline leaves the
    annotation unchanged, as `_has_flag` decides.

    Args:
        annot (DictionaryObject): The annotation dictionary for the text field.
        val (bool): True to enable multiline, False to disable.

    Raises:
        ValueError: If the flags aren't a number, or they are changed and the
            `/Parent` chain has a cycle before any flags are found.
    """
    if val or _has_flag(annot, MULTILINE):
        update_field_flag(annot, MULTILINE, bool(val))


def update_text_field_comb(annot: DictionaryObject, val: bool) -> None:
    """
    Updates the comb property of a text field annotation.

    This function modifies the Ff (flags) entry of the field, as
    `update_field_flag` does, to enable or disable the comb property of the
    text field, which displays fixed character positions for fields with a
    maximum length. Disabling a field that is not a comb field leaves the
    annotation unchanged, as `_has_flag` decides.

    Args:
        annot (DictionaryObject): The annotation dictionary for the text field.
        val (bool): True to enable comb, False to disable.

    Raises:
        ValueError: If the flags aren't a number, or they are changed and the
            `/Parent` chain has a cycle before any flags are found.
    """
    if val or _has_flag(annot, COMB):
        update_field_flag(annot, COMB, bool(val))


def _has_flag(annot: DictionaryObject, flag: int) -> bool:
    """
    Checks whether a text field's widget or its field has a field flag.

    A widget's own flags hide its field's from `check_field_flag`, and
    `update_field_flag` changes both, so a flag that only the field has
    still needs clearing.

    Args:
        annot (DictionaryObject): The widget annotation.
        flag (int): The bit flag to check.

    Returns:
        bool: True if the widget, or the field it belongs to, has the flag,
            its own or inherited.

    Raises:
        ValueError: If the flags found aren't a number.
    """
    return check_field_flag(annot, flag) or check_field_flag(
        get_widget_field(annot), flag
    )


def update_text_field_max_length(annot: DictionaryObject, val: int | None) -> None:
    """
    Updates the maximum length of a text field annotation.

    This function sets the MaxLen entry of the field, as `_set_field_entry`
    does, which specifies the maximum number of characters that can be
    entered into the text field. None removes the entry from the annotation
    and its own field, since the field's maximum length is inheritable.

    Args:
        annot (DictionaryObject): The annotation dictionary for the text field.
        val (int | None): The maximum number of characters allowed in the text
            field, or None to remove the limit.

    Raises:
        ValueError: If None is given and a parent field shared with other
            fields sets the maximum length, or the `/Parent` chain has a cycle.
    """
    if val is None:
        remove_field_entry(annot, MaxLen, _read_max_length)
    else:
        _set_field_entry(annot, MaxLen, NumberObject(val))
