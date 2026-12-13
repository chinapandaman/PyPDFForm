# -*- coding: utf-8 -*-
# pyright: reportArgumentType=error, reportIndexIssue=error, reportOperatorIssue=error
# pyright: reportGeneralTypeIssues=error, reportAttributeAccessIssue=error
"""
Module representing a text field widget.

This module defines the Text class, which is a subclass of the
Widget class. It represents a text field form field in a PDF document,
allowing users to enter text.
"""

from typing import Optional

from .base import Widget
from .rules import FONT_RULES, Boolean, Integer, TextValue, ValueRule


class Text(Widget[str | int | float]):
    """
    Represents a text field widget.

    The Text class provides a concrete implementation for text field
    form fields. It inherits from the Widget class and implements
    the value, value_rule, and sample_value properties. It
    also defines a number of attributes that can be used to customize
    the appearance and behavior of the text field, such as font,
    font_size, font_color, comb, alignment, and multiline.
    """

    TYPE_SPECIFIC_PROPERTIES = frozenset(
        {
            "font",
            "font_size",
            "font_color",
            "comb",
            "alignment",
            "multiline",
            "max_length",
        }
    )
    READ_PROPERTIES = Widget.READ_PROPERTIES | {
        "font",
        "font_size",
        "font_color",
        "comb",
        "alignment",
        "multiline",
        "max_length",
    }
    CLEARABLE_PROPERTIES = Widget.CLEARABLE_PROPERTIES | {"alignment", "max_length"}
    PROPERTY_RULES = {
        **Widget.PROPERTY_RULES,
        **FONT_RULES,
        "comb": Boolean(),
        "alignment": Integer(0, 2),
        "multiline": Boolean(),
        "max_length": Integer(minimum=1),
    }

    def __init__(
        self,
        name: str | None,
        value: str | None = None,
    ) -> None:
        """
        Initializes a text field widget.

        Args:
            name (str | None): The name of the text field.
            value (str | None): The initial value of the text field. Defaults to None.

        Attributes:
            font (str): The font resource name of the text field, such as
                `/Helv`. Defaults to None.
            font_size (float): The font size of the text field, where 0 sizes
                the text to fit. Defaults to None.
            font_color (tuple): The RGB font color of the text field, each
                component from 0 to 1. A list is stored as a tuple. Defaults
                to None.
            comb (bool): Whether the text field is a comb field. Defaults to None.
            alignment (int): The alignment of the text field: 0 for left, 1
                for center, or 2 for right. Defaults to None.
            multiline (bool): Whether the text field is multiline. Defaults to None.
            max_length (int): The maximum length of the text field. Defaults to None.
        """
        super().__init__(name, value)
        self.SET_ATTR_TRIGGER_HOOK_MAP.update(
            {
                "font": "update_text_field_font",
                "font_size": "update_text_field_font_size",
                "font_color": "update_text_field_font_color",
                "comb": "update_text_field_comb",
                "alignment": "update_text_field_alignment",
                "multiline": "update_text_field_multiline",
                "max_length": "update_text_field_max_length",
            }
        )

        self.font: Optional[str] = None
        self.font_size: Optional[float] = None
        self.font_color: Optional[tuple] = None
        self.comb: Optional[bool] = None
        self.alignment: Optional[int] = None
        self.multiline: Optional[bool] = None
        self.max_length: Optional[int] = None

    @property
    def value(self) -> str | None:
        """
        Returns the value of the text field.

        If the value is an integer or float, it is converted to a string.

        Returns:
            str | None: The text, or None when the field has no value.
        """
        if isinstance(self._value, (int, float)):
            return str(self._value)

        return self._value

    @value.setter
    def value(self, value: str | int | float | None) -> None:
        """
        Sets the value of the text field.

        Args:
            value (str | int | float | None): The value to set, as `value_rule`
                describes, or None for the value the PDF holds, as
                `assign_value` describes.

        Raises:
            InvalidInputError: If the value isn't allowed. The error names
                the field.
        """
        self.assign_value(value)

    @property
    def value_rule(self) -> ValueRule:
        """
        Returns the rule for the text field's values.

        A value is a string, or a finite integer or float. With a maximum
        length, its text can't be longer, and a number must be an integer.

        Returns:
            ValueRule: The rule, which also gives the field's schema.
        """
        return TextValue(self.max_length)

    @property
    def sample_value(self) -> str:
        """
        Returns a sample value for the text field.

        The sample value is used to generate example data for the
        text field. It returns the name of the field, truncated to
        the maximum length if specified, or an empty string for a field
        without a name.

        Returns:
            str: A sample value for the text field.
        """
        name = self.name or ""
        return name[: self.max_length] if self.max_length is not None else name
