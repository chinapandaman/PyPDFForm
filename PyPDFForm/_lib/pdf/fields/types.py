"""
Read the type of widget an annotation is, from its field type, its flags and
the action of an image field.
"""

from typing import Any

from pypdf.generic import DictionaryObject

from ...backends.pypdf.adapter import get_dictionary, get_entry
from ...core.constants import IMAGE_IMPORT_JAVASCRIPT, PUSHBUTTON
from ...core.errors import UnsupportedFeatureValueError
from ...core.pdf_names import (
    AS,
    DV,
    FT,
    JS,
    A,
    Btn,
    Ch,
    Ff,
    Off,
    Parent,
    Sig,
    Subtype,
    Tx,
    Widget,
    Yes,
)
from ...model.widgets.checkbox import Checkbox
from ...model.widgets.dropdown import Dropdown
from ...model.widgets.image import Image
from ...model.widgets.radio import Radio
from ...model.widgets.signature import Signature
from ...model.widgets.text import Text
from ..objects import find_pattern_match, has_name
from .inheritance import get_inherited_value
from .keys import get_widget_field

# the field flag bit of a radio button
RADIO = 1 << 15


# an image field is a pushbutton, so it is found by the action that imports
# its image before its field type is read
IMAGE_PATTERN = {A: {JS: IMAGE_IMPORT_JAVASCRIPT}}

# the middleware type of each field type (/FT), except buttons, which
# _get_button_type tells apart
FIELD_TYPES = ((Sig, Signature), (Tx, Text), (Ch, Dropdown))


def get_field_flags(widget: DictionaryObject) -> int:
    """
    Reads the field flags (`/Ff`) of the field a widget belongs to.

    The flags are those of the field the widget belongs to, as
    `get_widget_field` describes, resolved from that field and the fields
    along its `/Parent` chain, so the flags of a lower field take precedence
    over the ones above it. ISO 32000-1 (12.7.3.1) gives field flags to
    fields, so a separate widget's own flags aren't read, as pypdf, Poppler
    and PDFium don't read them, though qpdf and MuPDF read them first. When
    the widget's field is an empty parent, which has no flags, they are read
    from the widget instead. The AcroForm has no default for them. A cycle in
    the chain before any flags are found reads as no flags, so a PDF with one
    can still be opened; changing a flag of such a field raises instead.
    Missing or null flags read as no flags; flags that aren't a number raise,
    as `parse_field_flags` describes.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        int: The flags, 0 when nothing sets them.

    Raises:
        ValueError: If the resolved flags aren't a number.
    """
    # an empty parent is falsy, so the widget's own flags are read
    return _read_flags(get_widget_field(widget) or widget)


def check_field_flag(widget: DictionaryObject, flag: int) -> bool:
    """
    Checks whether a field flag, such as `READ_ONLY`, is set for a widget.

    The flag is read from the field the widget belongs to, as
    `get_field_flags` describes, so a separate widget's own flags aren't
    read.

    Args:
        widget (DictionaryObject): The widget annotation.
        flag (int): The bit flag to check.

    Returns:
        bool: True if the flag is set.

    Raises:
        ValueError: If the resolved flags aren't a number.
    """
    return bool(get_field_flags(widget) & flag)


def check_field_or_widget_flag(widget: DictionaryObject, flag: int) -> bool:
    """
    Checks whether a field flag is set for a widget's field or in its own flags.

    The field's flags are read as `get_field_flags` reads them. A separate
    widget's own flags (`/Ff`), which qpdf and MuPDF read first, count too,
    for checks that a reader of either must agree with, such as whether a
    field can be signed, and whether a flag needs clearing, since
    `update_field_flag` changes both.

    Args:
        widget (DictionaryObject): The widget annotation.
        flag (int): The bit flag to check.

    Returns:
        bool: True if the field's flags or the widget's own have the flag.

    Raises:
        ValueError: If the field's flags, or the widget's own, aren't a
            number.
    """
    return check_field_flag(widget, flag) or bool(
        parse_field_flags(get_entry(widget, Ff)) & flag
    )


def _read_flags(node: DictionaryObject) -> int:
    """
    Reads the field flags (`/Ff`) of a field, its own or inherited.

    Args:
        node (DictionaryObject): The field, or a widget merged with its field.

    Returns:
        int: The flags, resolved from the field and the fields along its
            `/Parent` chain, as `get_field_flags` describes, 0 when nothing
            sets them.

    Raises:
        ValueError: If the resolved flags aren't a number.
    """
    return parse_field_flags(get_inherited_value(node, Ff))


def parse_field_flags(value: Any) -> int:
    """
    Converts resolved field flags (`/Ff`) to an integer.

    Flags that aren't a number aren't read as no flags, since the field's
    actual flags are unknown, so opening the PDF or changing a flag raises
    instead, wherever along the `/Parent` chain they are found.

    Args:
        value (Any): The resolved flags, or None when nothing sets them.

    Returns:
        int: The flags, 0 when nothing sets them.

    Raises:
        ValueError: If the flags aren't a number.
    """
    if value is None:
        return 0
    # a PDF boolean is a BooleanObject, which isn't an int
    if isinstance(value, (int, float)):
        return int(value)

    # malformed PDF data, raised like the other errors of field entries
    msg = f"Cannot read the field flags: /Ff {value!r} is not a number."
    raise UnsupportedFeatureValueError(msg)


def is_pushbutton(widget: DictionaryObject) -> bool:
    """
    Checks whether the field of a widget annotation is a pushbutton.

    The flag is read from the field the widget belongs to, as
    `get_field_flags` describes, as the radio flag is, so every widget of a
    field has the same type.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        bool: True if the field sets the Pushbutton flag.
    """
    return check_field_flag(widget, PUSHBUTTON)


def get_widget_type(widget: DictionaryObject) -> type | None:
    """
    Gets the middleware type of a widget annotation from its fixed entries.

    Image fields, which are pushbuttons, are found by their action first.
    Other widgets get the middleware type of their field type (`/FT`), which
    is resolved from the widget and the fields along its `/Parent` chain, so
    the type of the widget or a lower field takes precedence over the ones
    above it. The AcroForm has no default for it, and a `/Parent` cycle before
    it is found reads as no type, as a missing or null one does. Buttons are
    told apart by `_get_button_type`, which doesn't read their appearance
    state (`/AS`), since filling changes it: a checked checkbox whose on state
    isn't `/Yes` is still a checkbox, and a field keeps its type as it is
    filled, rebuilt, or copied.

    Args:
        widget (DictionaryObject): The widget annotation dictionary.

    Returns:
        type | None: The middleware type, such as `Checkbox`, or None if the
            annotation is not a supported widget.
    """
    if get_entry(widget, Subtype) != Widget:
        return None
    if find_pattern_match(IMAGE_PATTERN, widget):
        return Image

    field_type = get_inherited_value(widget, FT)
    if field_type == Btn:
        return _get_button_type(widget)
    for value, _type in FIELD_TYPES:
        if field_type == value:
            return _type

    return None


def _get_button_type(widget: DictionaryObject) -> type | None:
    """
    Gets the middleware type of a widget whose field type is `/Btn`.

    A button without an appearance state (`/AS`), or whose field sets the
    Pushbutton flag, has no value, so it is neither a checkbox nor a radio
    button. The state itself isn't read, since filling changes it, so a field
    keeps its type as it is filled, rebuilt, or copied.

    A widget with a name, or without a parent field, is a field of its own,
    as `get_widget_field` describes. It is a radio button with one option
    when its flags, resolved along its `/Parent` chain, set the radio flag,
    and a checkbox otherwise, even when its parent is a button field.

    A widget without a name is an option of its parent field. It is a radio
    button when it repeats the field type, as ReportLab writes options, and
    the field is a button field, or when the field sets the radio flag. That
    flag is resolved from the field and the fields above it, not the option's
    own flags, so every option of a group has one type. Otherwise, since not
    every PDF sets the radio flag, it is a checkbox when the field's default
    value (`/DV`), resolved from the field and the fields above it, is `/Yes`
    or `/Off`, and a radio button when it isn't.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        type | None: `Checkbox`, `Radio`, or None when the widget is neither.
    """
    if AS not in widget or is_pushbutton(widget):
        return None

    field = get_dictionary(widget, Parent)
    if field is None or has_name(widget):
        return Radio if check_field_flag(widget, RADIO) else Checkbox

    if get_entry(widget, FT) == Btn:
        # reportlab creation pattern
        return Radio if get_inherited_value(field, FT) == Btn else Checkbox
    if _read_flags(field) & RADIO:
        return Radio
    # a radio group's /DV can be /Yes or /Off too, so the radio flag comes first
    return Checkbox if get_inherited_value(field, DV) in (Yes, Off) else Radio
