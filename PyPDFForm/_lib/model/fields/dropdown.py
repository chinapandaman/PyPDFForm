"""
The `DropdownField` class, which describes a dropdown to create, such as its
options, dimensions, and styling.
"""

from dataclasses import dataclass

from ...core.constants import REQUIRED_FIELD_ARGUMENTS
from ...core.rules.properties import Number
from ...core.rules.sequences import Choice, Choices, Color
from ..widgets.dropdown import Dropdown
from .base import Field


@dataclass
class DropdownField(Field):
    """
    Represents a dropdown field in a PDF document.

    This dataclass extends the `Field` base class and defines the specific
    attributes that can be configured for a dropdown selection field.

    Attributes:
        options (list[Choice] | None): A list of options
            available in the dropdown, at least one, which is selected. Each
            option can be a string, using the same display and export value,
            or a tuple of strings (display value, export value).
        width (float | None): The width of the dropdown field.
        height (float | None): The height of the dropdown field.
        font (str | None): The font to use for the dropdown text.
        font_size (float | None): The font size for the dropdown text.
        font_color (tuple[float, ...] | None): The color of the font as an RGB or RGBA tuple.
        bg_color (tuple[float, ...] | None): The background color of the dropdown field.
        border_color (tuple[float, ...] | None): The color of the dropdown's border.
        border_width (float | None): The width of the dropdown's border.
    """

    MIDDLEWARE = Dropdown
    ARGUMENT_RULES = {
        **Field.ARGUMENT_RULES,
        "options": Choices(min_items=1),
        **{
            name: Dropdown.PROPERTY_RULES[name]
            for name in ("width", "height", "font", "font_size", "font_color")
        },
        "bg_color": Color(alpha=True),
        "border_color": Color(alpha=True),
        "border_width": Number(minimum=0),
    }
    NULLABLE_ARGUMENTS = (
        frozenset(ARGUMENT_RULES) - REQUIRED_FIELD_ARGUMENTS - {"options"}
    )

    options: list[Choice] | None = None
    width: float | None = None
    height: float | None = None
    # pylint: disable=R0801
    font: str | None = None
    font_size: float | None = None
    font_color: tuple[float, ...] | None = None
    bg_color: tuple[float, ...] | None = None
    border_color: tuple[float, ...] | None = None
    border_width: float | None = None
