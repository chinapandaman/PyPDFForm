# -*- coding: utf-8 -*-
# pyright: reportArgumentType=error, reportIndexIssue=error, reportOperatorIssue=error
# pyright: reportGeneralTypeIssues=error, reportAttributeAccessIssue=error
"""
Module representing a radio button widget.

This module defines the Radio class, which is a subclass of the
Checkbox class. It represents a radio button form field in a PDF
document, allowing users to select one option from a group of choices.
"""

from typing import Any

from ..errors import field_label
from .base import PreparedValue, PropertyUpdate
from .checkbox import Checkbox
from .rules import Selection


class Radio(Checkbox[int]):
    """
    Represents a radio button widget.

    The Radio class provides a concrete implementation for radio button
    form fields. It inherits from the Checkbox class and implements
    the value_rule and sample_value properties.
    """

    def __init__(
        self,
        name: str | None,
        value: int | None = None,
    ) -> None:
        """
        Initializes a radio button widget.

        Args:
            name (str | None): The name of the radio button.
            value (int | None): The initial value of the radio button. Defaults to None.

        Attributes:
            number_of_options (int): The number of options for the radio button.
            unselectable_options (list): The indices of the options whose
                normal appearance (`/N`) has no on state, which can't be
                selected, in order.
        """
        super().__init__(name, value)

        self.number_of_options: int = 0
        self.unselectable_options: list[int] = []

    def prepare_property(self, name: str, value: Any) -> tuple[object, PropertyUpdate]:
        """
        Validates a hooked property value before the radio group changes.

        A coordinate or dimension applies to every option, so it is stored as
        one value per option, as reopening the PDF reports it. `size` stays a
        single value because it is not read back from the PDF.

        Args:
            name (str): The name of the property.
            value (Any): The proposed value of the property.

        Returns:
            tuple[object, PropertyUpdate]: The value to store on the widget and
                the hook and argument to queue.

        Raises:
            InvalidInputError: Raised when a property that can't be cleared
                is set to None, or a value is of the wrong type, such as
                geometry that isn't a number, which is also a `TypeError`, or
                when a value is out of range or not finite, which is also a
                `ValueError`.
        """
        stored, update = super().prepare_property(name, value)
        if name in self.GEOMETRY_PROPERTIES & self.READ_PROPERTIES:
            stored = [stored] * self.number_of_options

        return stored, update

    def prepare_value(self, value: int | None) -> PreparedValue[int]:
        """
        Prepares a radio selection without changing the current value.

        Integer indices are checked against the current option count. The
        inherited value setter and PDF filling use this same preparation step.

        Args:
            value (int | None): The proposed index of the option to select.

        Returns:
            PreparedValue: The selection to apply after validation succeeds.

        Raises:
            InvalidInputError: If an integer index is outside the current
                options. It is also a `ValueError`.
        """
        self.validate_choice_index(value)
        return super().prepare_value(value)

    @property
    def value_rule(self) -> Selection:
        """
        Returns the rule for the radio group's values: the index of an option.

        Its schema leaves out the options that can't be selected, which
        filling rejects as an unsupported feature.

        Returns:
            Selection: The rule, which also gives the group's schema.
        """
        return Selection(self.number_of_options, unselectable=self.unselectable_options)

    def validate_choice_index(self, value: object) -> None:
        """
        Validates an integer selection against the current radio option count.

        Other values, including None for an unset selection, are checked by
        `value_rule` when they come from the caller.

        Args:
            value (object): The proposed value of the radio button group.

        Raises:
            InvalidInputError: If an integer index is outside the current
                options. It is also a `ValueError`.
        """
        if isinstance(value, int) and not isinstance(value, bool):
            self.value_rule.check_index(value, field_label(self.name, self))

    @property
    def sample_value(self) -> int | None:
        """
        Returns a sample value for the radio button.

        The sample value is used to generate example data for the
        radio button field. It returns the index of the last option
        in the group that can be selected, or None when there is none so
        sample data can omit the field.

        Returns:
            int | None: The last option index, or None when there are no options.
        """
        selectable = [
            each
            for each in range(self.number_of_options)
            if each not in self.unselectable_options
        ]
        return selectable[-1] if selectable else None
