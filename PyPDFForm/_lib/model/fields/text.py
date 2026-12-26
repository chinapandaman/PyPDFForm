"""
The `TextField` class, which describes a text field to create, such as its
dimensions, styling, and behavior.
"""

from dataclasses import dataclass

from ...core.constants import REQUIRED_FIELD_ARGUMENTS
from ...core.errors import InvalidInputValueError
from ...core.rules.properties import Number
from ...core.rules.sequences import Color
from ..widgets.text import Text
from .base import Field


@dataclass
class TextField(Field):
    """
    Represents a text field in a PDF document.

    This dataclass extends the `Field` base class and defines the specific
    attributes that can be configured for a text input field.

    Attributes:
        width (float | None): The width of the text field.
        height (float | None): The height of the text field.
        max_length (int | None): The maximum number of characters allowed in the text field.
        comb (bool | None): If True, the text field will display characters
            individually in a row of boxes, one for each of `max_length`
            characters, which must then be set.
        font (str | None): The font to use for the text field.
        font_size (float | None): The font size for the text.
        font_color (tuple[float, ...] | None): The color of the font as an RGB or RGBA tuple.
        bg_color (tuple[float, ...] | None): The background color of the text field.
        border_color (tuple[float, ...] | None): The color of the text field's border.
        border_width (float | None): The width of the text field's border.
        alignment (int | None): The text alignment within the field (e.g., 0 for left, 1 for
            center, 2 for right).
        multiline (bool | None): If True, the text field can display multiple lines of text.
    """

    MIDDLEWARE = Text
    ARGUMENT_RULES = {
        **Field.ARGUMENT_RULES,
        **{
            name: Text.PROPERTY_RULES[name]
            for name in (
                "width",
                "height",
                "max_length",
                "comb",
                "font",
                "font_size",
                "font_color",
                "alignment",
                "multiline",
            )
        },
        "bg_color": Color(alpha=True),
        "border_color": Color(alpha=True),
        "border_width": Number(minimum=0),
    }
    NULLABLE_ARGUMENTS = frozenset(ARGUMENT_RULES) - REQUIRED_FIELD_ARGUMENTS
    # check_combination: a comb field has a maximum length
    SCHEMA_CONDITIONS = (
        {
            "if": {"properties": {"comb": {"const": True}}, "required": ["comb"]},
            "then": {
                "properties": {"max_length": {"type": "integer"}},
                "required": ["max_length"],
            },
        },
    )

    width: float | None = None
    height: float | None = None
    max_length: int | None = None
    comb: bool | None = None
    font: str | None = None
    font_size: float | None = None
    font_color: tuple[float, ...] | None = None
    bg_color: tuple[float, ...] | None = None
    border_color: tuple[float, ...] | None = None
    border_width: float | None = None
    alignment: int | None = None
    multiline: bool | None = None

    def check_combination(self, subject: str) -> None:
        """
        Checks that a comb field has a maximum length, which sets its boxes.

        Args:
            subject (str): What the field is, for errors.

        Raises:
            InvalidInputError: If `comb` is True and `max_length` isn't set.
                It is also a `ValueError`.
        """
        if self.comb and self.max_length is None:
            msg = f"{subject} argument 'comb' requires 'max_length' to be set."
            raise InvalidInputValueError(msg)
