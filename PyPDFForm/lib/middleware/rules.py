# -*- coding: utf-8 -*-
"""
Rules for the values of widget properties.

Each middleware widget class declares a rule for each property it hooks, in
`PROPERTY_RULES`. A rule checks a value assigned to the property before the
widget changes, and gives the value to store, so a widget holds only values
its PDF stores and reads back the same way. A value of the wrong type is an
`InvalidInputError` that is also a `TypeError`, and a value of the right type
that is out of range, not finite, or of the wrong length is one that is also a
`ValueError`. `None` is handled by the widget, not by the rules.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from math import isfinite
from typing import Any

from ..adapter import readable
from ..errors import InvalidInputTypeError, InvalidInputValueError


def _type_name(value: Any) -> str:
    """
    Names the type of a value for an error message.

    Args:
        value (Any): The value.

    Returns:
        str: The name of its type, such as `str`.
    """
    return type(value).__name__


class PropertyRule(ABC):
    """
    Checks a value assigned to a widget property.

    Subclasses implement `check`.
    """

    @abstractmethod
    def check(self, value: Any, subject: str) -> Any:
        """
        Checks a value that isn't None and gives the value to store.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors, such as
                `Text field 'test' property 'alignment'`.

        Returns:
            Any: The value to store on the widget and pass to its hook.

        Raises:
            InvalidInputError: If the value isn't allowed.
        """


class Boolean(PropertyRule):
    """
    A property that is True or False, such as `readonly`.
    """

    def check(self, value: Any, subject: str) -> bool:
        """
        Checks that a value is a boolean.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            bool: The value.

        Raises:
            InvalidInputError: If the value isn't a boolean, such as `1` or
                `"yes"`. It is also a `TypeError`.
        """
        if not isinstance(value, bool):
            msg = f"{subject} must be True or False, not {_type_name(value)}."
            raise InvalidInputTypeError(msg)

        return value


class Number(PropertyRule):
    """
    A property that is a finite integer or float, such as `font_size`.

    Booleans aren't numbers here, although `bool` subclasses `int`.

    Attributes:
        minimum (float | None): The smallest value allowed, or None.
        maximum (float | None): The largest value allowed, or None. A rule
            with a maximum also has a minimum.
    """

    TYPES = (int, float)
    TYPE_DESCRIPTION = "an integer or float"

    def __init__(
        self, minimum: float | None = None, maximum: float | None = None
    ) -> None:
        """
        Initializes the rule.

        Args:
            minimum (float | None): The smallest value allowed, or None for no
                limit. Defaults to None.
            maximum (float | None): The largest value allowed, or None for no
                limit, which requires a minimum. Defaults to None.
        """
        super().__init__()
        self.minimum = minimum
        self.maximum = maximum

    def check(self, value: Any, subject: str) -> int | float:
        """
        Checks that a value is a number of the allowed type and range.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            int | float: The value.

        Raises:
            InvalidInputError: If the value isn't of the allowed type, such as
                a boolean or a string, which is also a `TypeError`, or isn't
                finite or is out of range, which is also a `ValueError`.
        """
        # bool subclasses int, so the type check alone would accept booleans
        if isinstance(value, bool) or not isinstance(value, self.TYPES):
            msg = f"{subject} must be {self.TYPE_DESCRIPTION}, not {_type_name(value)}."
            raise InvalidInputTypeError(msg)
        # an int is always finite, and too large for isfinite to convert
        if isinstance(value, float) and not isfinite(value):
            msg = f"{subject} must be finite, not {value!r}."
            raise InvalidInputValueError(msg)
        if (self.minimum is not None and value < self.minimum) or (
            self.maximum is not None and value > self.maximum
        ):
            msg = f"{subject} must be {self._describe_range()}, not {value!r}."
            raise InvalidInputValueError(msg)

        return value

    def _describe_range(self) -> str:
        """
        Describes the allowed range for an error message.

        Returns:
            str: The range, such as `at least 1` or `from 0 to 2`.
        """
        if self.maximum is None:
            return f"at least {self.minimum}"
        return f"from {self.minimum} to {self.maximum}"


class Integer(Number):
    """
    A property that is an integer, such as `alignment`.

    Floats aren't accepted, even integral ones such as `2.0`, and neither are
    booleans.
    """

    TYPES = (int,)
    TYPE_DESCRIPTION = "an integer"


class String(PropertyRule):
    """
    A property that is a string, such as `tooltip` or `font`.
    """

    def check(self, value: Any, subject: str) -> str:
        """
        Checks that a value is a string.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            str: The value.

        Raises:
            InvalidInputError: If the value isn't a string. It is also a
                `TypeError`.
        """
        if not isinstance(value, str):
            msg = f"{subject} must be a string, not {_type_name(value)}."
            raise InvalidInputTypeError(msg)

        return value


class Script(PropertyRule):
    """
    A JavaScript property: the script, a path to a file with it, or an object
    with a `read` method, such as an open file.
    """

    def check(self, value: Any, subject: str) -> Any:
        """
        Checks that a value is a string or a readable object.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            Any: The value.

        Raises:
            InvalidInputError: If the value is neither a string nor readable.
                It is also a `TypeError`.
        """
        if not isinstance(value, str) and not readable(value):
            msg = (
                f"{subject} must be a string or a readable file object, "
                f"not {_type_name(value)}."
            )
            raise InvalidInputTypeError(msg)

        return value


class Color(PropertyRule):
    """
    An RGB color, such as `font_color`: a tuple or list of three numbers from
    0 to 1, stored as a tuple.
    """

    COMPONENT = Number(0, 1)

    def check(self, value: Any, subject: str) -> tuple:
        """
        Checks that a value is an RGB color and gives it as a tuple.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            tuple: The color as a tuple, so changing an assigned list
                afterwards doesn't change the widget.

        Raises:
            InvalidInputError: If the value isn't a tuple or list, or a
                component isn't a number, which is also a `TypeError`, or the
                value doesn't have three components, or a component isn't
                finite or is outside 0 to 1, which is also a `ValueError`.
        """
        if not isinstance(value, (tuple, list)):
            msg = (
                f"{subject} must be a tuple or list of three numbers, "
                f"not {_type_name(value)}."
            )
            raise InvalidInputTypeError(msg)
        if len(value) != 3:
            msg = f"{subject} must have three components, not {len(value)}."
            raise InvalidInputValueError(msg)

        return tuple(
            self.COMPONENT.check(each, f"{subject} component {i}")
            for i, each in enumerate(value)
        )


def _is_sequence(value: Any) -> bool:
    """
    Checks whether a value is a sequence other than a string or bytes.

    Args:
        value (Any): The value.

    Returns:
        bool: True for a sequence such as a list, tuple, or `UserList`.
    """
    return isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    )


class Choices(PropertyRule):
    """
    Dropdown choices: a sequence other than a string, such as a list or tuple,
    whose items are strings or `(display, export)` pairs of strings, stored as
    a tuple of strings and tuples.
    """

    def check(self, value: Any, subject: str) -> tuple:
        """
        Checks that a value is a sequence of choices and gives it as a tuple.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            tuple: The choices, each a string or a tuple of two strings, so
                changing an assigned list or pair afterwards doesn't change
                the widget.

        Raises:
            InvalidInputError: If the value isn't a sequence other than a
                string or bytes, or a choice is neither a string nor such a
                sequence of strings, which is also a `TypeError`, or a pair
                doesn't have two items, which is also a `ValueError`.
        """
        if not _is_sequence(value):
            msg = (
                f"{subject} must be a list, tuple, or other sequence of "
                f"choices, not {_type_name(value)}."
            )
            raise InvalidInputTypeError(msg)

        return tuple(
            self._check_choice(each, f"{subject} choice {i}")
            for i, each in enumerate(value)
        )

    @staticmethod
    def _check_choice(choice: Any, subject: str) -> str | tuple:
        """
        Checks one choice.

        Args:
            choice (Any): The choice.
            subject (str): What the choice is, for errors.

        Returns:
            str | tuple: The choice, a pair as a tuple.

        Raises:
            InvalidInputError: If the choice is neither a string nor a pair of
                strings.
        """
        if isinstance(choice, str):
            return choice
        if not _is_sequence(choice) or not all(
            isinstance(each, str) for each in choice
        ):
            msg = (
                f"{subject} must be a string or a (display, export) pair of "
                f"strings, not {choice!r}."
            )
            raise InvalidInputTypeError(msg)
        if len(choice) != 2:
            msg = f"{subject} must have two items, not {len(choice)}."
            raise InvalidInputValueError(msg)

        return tuple(choice)


FONT_RULES = {
    "font": String(),
    "font_size": Number(minimum=0),
    "font_color": Color(),
}
"""The rules of the font properties that text fields and dropdowns share."""
