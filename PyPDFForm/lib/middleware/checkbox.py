# -*- coding: utf-8 -*-
# pyright: reportArgumentType=error, reportIndexIssue=error, reportOperatorIssue=error
# pyright: reportGeneralTypeIssues=error, reportAttributeAccessIssue=error
"""
Module representing a checkbox widget.

This module defines the Checkbox class, which is a subclass of the
Widget class. It represents a checkbox form field in a PDF document.
"""

from typing import Any, Optional, TypeVar

from .base import Widget
from .rules import CheckboxValue, Number, ValueRule

_ButtonValue = TypeVar("_ButtonValue", bound=int)


class Checkbox(Widget[_ButtonValue]):
    """
    Represents a checkbox widget.

    The Checkbox class provides a concrete implementation for
    checkbox form fields. It inherits from the Widget class and
    implements the value_rule and sample_value properties.
    """

    TYPE_SPECIFIC_PROPERTIES = frozenset({"size"})
    GEOMETRY_PROPERTIES = Widget.GEOMETRY_PROPERTIES | {"size"}
    PROPERTY_RULES = {**Widget.PROPERTY_RULES, "size": Number(minimum=0)}

    def __init__(
        self,
        name: str | None,
        value: _ButtonValue | None = None,
    ) -> None:
        """
        Initializes a checkbox widget.

        Args:
            name (str | None): The name of the checkbox.
            value (_ButtonValue | None): A checkbox state or radio index. Defaults to None.

        Attributes:
            size (int): The size of the checkbox. Defaults to None.
        """
        super().__init__(name, value)
        self.SET_ATTR_TRIGGER_HOOK_MAP.update(
            {
                "size": "update_check_radio_size",
            }
        )

        self.size: Optional[float] = None

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Custom attribute setter for the Checkbox class.

        The parent class's setter validates the attribute and queues its hook.
        When 'size' is set after construction, both 'width' and 'height' are then
        set to the same value, ensuring the checkbox remains square and all
        relevant hooks are queued.

        Args:
            name (str): The name of the attribute to set.
            value (Any): The value to set for the attribute.

        Raises:
            InvalidInputError: Raised when the size is None or not a number,
                which is also a `TypeError`, or is negative or not finite,
                which is also a `ValueError`.
        """
        constructed = name in self.__dict__
        super().__setattr__(name, value)
        if name == "size" and constructed:
            super().__setattr__("width", value)
            super().__setattr__("height", value)

    @property
    def value_rule(self) -> ValueRule:
        """
        Returns the rule for the checkbox's values: True or False.

        Returns:
            ValueRule: The rule, which also gives the checkbox's schema.
        """
        return CheckboxValue()

    @property
    def sample_value(self) -> bool | int | None:
        """
        Returns a sample value for the checkbox.

        The sample value is used to generate example data for the
        checkbox field.

        Returns:
            bool | int | None: A sample value for the checkbox or its subclasses.
        """
        return True
