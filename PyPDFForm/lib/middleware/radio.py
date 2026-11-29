# -*- coding: utf-8 -*-
"""
Module representing a radio button widget.

This module defines the Radio class, which is a subclass of the
Checkbox class. It represents a radio button form field in a PDF
document, allowing users to select one option from a group of choices.
"""

from typing import Any

from ..errors import InvalidInputValueError, field_label
from .base import PreparedValue
from .checkbox import Checkbox


class Radio(Checkbox):
    """
    Represents a radio button widget.

    The Radio class provides a concrete implementation for radio button
    form fields. It inherits from the Checkbox class and implements
    the schema_definition and sample_value properties.
    """

    def __init__(
        self,
        name: str,
        value: int = None,
    ) -> None:
        """
        Initializes a radio button widget.

        Args:
            name (str): The name of the radio button.
            value (int): The initial value of the radio button. Defaults to None.

        Attributes:
            number_of_options (int): The number of options for the radio button.
        """
        super().__init__(name, value)

        self.number_of_options: int = 0

    def prepare_property(self, name: str, value: Any) -> tuple[Any, Any]:
        """
        Validates a hooked property value before the radio group changes.

        A coordinate or dimension applies to every option, so it is stored as
        one value per option, as reopening the PDF reports it. `size` stays a
        single value because it is not read back from the PDF.

        Args:
            name (str): The name of the property.
            value (Any): The proposed value of the property.

        Returns:
            tuple[Any, Any]: The value to store on the widget and the value to
                pass to the property's hook.

        Raises:
            InvalidInputError: Raised when a property read back from the PDF
                is set to None, or a value is of the wrong type, such as
                geometry that isn't a number, which is also a `TypeError`, or
                when a value is out of range or not finite, which is also a
                `ValueError`.
        """
        value, hook_value = super().prepare_property(name, value)
        if name in self.GEOMETRY_PROPERTIES & self.READ_PROPERTIES:
            value = [value] * self.number_of_options

        return value, hook_value

    def prepare_value(self, value: Any) -> PreparedValue:
        """
        Prepares a radio selection without changing the current value.

        Integer indices are checked against the current option count. The
        inherited value setter and PDF filling use this same preparation step.

        Args:
            value (Any): The proposed index of the option to select.

        Returns:
            PreparedValue: The selection to apply after validation succeeds.

        Raises:
            InvalidInputError: If an integer index is outside the current
                options. It is also a `ValueError`.
        """
        self.validate_choice_index(value)
        return super().prepare_value(value)

    def choice_index_schema(self) -> dict:
        """
        Returns the schema definition for indices into the current radio group.

        Valid indices range from zero to the option count minus one. A group
        with no options explicitly rejects every integer selection.

        Returns:
            dict: A dictionary representing the schema definition for indices.
        """
        if self.number_of_options <= 0:
            return {"type": "integer", "not": {}}
        return {
            "type": "integer",
            "minimum": 0,
            "maximum": self.number_of_options - 1,
        }

    def validate_choice_index(self, value: object) -> None:
        """
        Validates an integer selection against the current radio option count.

        Non-integer values retain their existing handling, including None for
        an unset selection. Broader value-type validation is left to callers.

        Args:
            value (object): The proposed value of the radio button group.

        Raises:
            InvalidInputError: If an integer index is outside the current
                options. It is also a `ValueError`.
        """
        if isinstance(value, int) and not 0 <= value < self.number_of_options:
            msg = (
                f"{field_label(self.name, self)}: Choice index {value} must "
                f"satisfy 0 <= index < {self.number_of_options}."
            )
            raise InvalidInputValueError(msg)

    @property
    def schema_definition(self) -> dict:
        """
        Returns the schema definition for the radio button.

        The schema definition is a dictionary that describes the
        data type and other constraints for the radio button value,
        which is expected to be an integer representing the index
        of the selected option.

        Returns:
            dict: A dictionary representing the schema definition.
        """
        return {
            **super().schema_definition,
            **self.choice_index_schema(),
        }

    @property
    def sample_value(self) -> int | None:
        """
        Returns a sample value for the radio button.

        The sample value is used to generate example data for the
        radio button field. It returns the index of the last option
        in the group, or None when no options are available so sample data can
        omit the field.

        Returns:
            int | None: The last option index, or None when there are no options.
        """
        return self.number_of_options - 1 if self.number_of_options > 0 else None
