"""
The `CheckBoxField` class, which describes a checkbox to create, such as its
size, style, and colors.
"""

from dataclasses import dataclass

from ...core.constants import REQUIRED_FIELD_ARGUMENTS
from ...core.rules.properties import Number, OneOf
from ...core.rules.sequences import Color
from ..widgets.checkbox import Checkbox
from .base import Field


@dataclass
class CheckBoxField(Field):
    """
    Represents a checkbox field in a PDF document.

    This dataclass extends the `Field` base class and defines the specific
    attributes that can be configured for a checkbox field.

    Attributes:
        size (float | None): The size of the checkbox.
        button_style (str | None): The visual style of the checkbox button:
            "check", "circle", "cross", "star", or "diamond".
        tick_color (tuple[float, ...] | None): The color of the checkmark or tick.
        bg_color (tuple[float, ...] | None): The background color of the checkbox.
        border_color (tuple[float, ...] | None): The color of the checkbox's border.
        border_width (float | None): The width of the checkbox's border.
    """

    MIDDLEWARE = Checkbox
    ARGUMENT_RULES = {
        **Field.ARGUMENT_RULES,
        "size": Checkbox.PROPERTY_RULES["size"],
        "button_style": OneOf("check", "circle", "cross", "star", "diamond"),
        "tick_color": Color(),
        "bg_color": Color(alpha=True),
        "border_color": Color(alpha=True),
        "border_width": Number(minimum=0),
    }
    NULLABLE_ARGUMENTS = frozenset(ARGUMENT_RULES) - REQUIRED_FIELD_ARGUMENTS

    size: float | None = None
    button_style: str | None = None
    tick_color: tuple[float, ...] | None = None
    bg_color: tuple[float, ...] | None = None
    border_color: tuple[float, ...] | None = None
    border_width: float | None = None
