# -*- coding: utf-8 -*-
"""
Module representing a text field widget.

This module defines the Text class, which is a subclass of the
Widget class. It represents a text field form field in a PDF document,
allowing users to enter text.
"""

from typing import Any, Optional

from ..errors import InvalidInputValueError, field_label
from .base import Widget


class Text(Widget):
    """
    Represents a text field widget.

    The Text class provides a concrete implementation for text field
    form fields. It inherits from the Widget class and implements
    the value, schema_definition, and sample_value properties. It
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

    def __init__(
        self,
        name: str,
        value: str = None,
    ) -> None:
        """
        Initializes a text field widget.

        Args:
            name (str): The name of the text field.
            value (str): The initial value of the text field. Defaults to None.

        Attributes:
            font (str): The font resource name of the text field, such as
                `/Helv`. Defaults to None.
            font_size (float): The font size of the text field, where 0 sizes
                the text to fit. Defaults to None.
            font_color (tuple): The RGB font color of the text field. Defaults
                to None.
            comb (bool): Whether the text field is a comb field. Defaults to None.
            alignment (str): The alignment of the text field. Defaults to None.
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

    def prepare_property(self, name: str, value: Any) -> tuple[Any, Any]:
        """
        Validates a hooked property value before the text field changes.

        An integer maximum length must be at least one, and an integer
        alignment must be 0, 1, or 2, since reopening the PDF reports other
        values as None.

        Args:
            name (str): The name of the property.
            value (Any): The proposed value of the property.

        Returns:
            tuple[Any, Any]: The value to store on the widget and the value to
                pass to the property's hook.

        Raises:
            InvalidInputError: Raised when a property read back from the PDF
                is set to None, or geometry is not a number, which is also a
                `TypeError`, or when an integer maximum length is less than
                one, or an integer alignment isn't 0, 1, or 2, which is also a
                `ValueError`.
        """
        if name == "max_length" and isinstance(value, int) and value < 1:
            msg = f"{field_label(self.name, self)} max_length must be at least 1."
            raise InvalidInputValueError(msg)
        if name == "alignment" and isinstance(value, int) and value not in (0, 1, 2):
            msg = f"{field_label(self.name, self)} alignment must be 0, 1, or 2."
            raise InvalidInputValueError(msg)

        return super().prepare_property(name, value)

    @property
    def value(self) -> str:
        """
        Returns the value of the text field.

        If the value is an integer or float, it is converted to a string.

        Returns:
            str: The value of the text field.
        """
        if isinstance(self._value, (int, float)):
            return str(self._value)

        return self._value

    @value.setter
    def value(self, value: str) -> None:
        """
        Sets the value of the text field.

        Args:
            value (str): The value to set.
        """
        self.apply_value(self.prepare_value(value))

    @property
    def schema_definition(self) -> dict:
        """
        Returns the schema definition for the text field.

        The schema definition is a dictionary that describes the
        data type and other constraints for the text field value.

        Returns:
            dict: A dictionary representing the schema definition.
        """
        result = {"type": "string"}

        if self.max_length is not None:
            result["maxLength"] = self.max_length

        return {**result, **super().schema_definition}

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
