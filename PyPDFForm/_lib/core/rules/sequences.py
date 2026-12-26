"""
Rules for widget properties that are sequences, such as colors, the
coordinates of a radio group's options, and a dropdown's choices, and the
rules of the font properties, which include a color.
"""

from collections.abc import Sequence
from typing import Any

from ..errors import InvalidInputTypeError, InvalidInputValueError
from .properties import Number, PropertyRule, String, type_name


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


class Numbers(PropertyRule):
    """
    An argument that is a sequence of finite numbers, such as the `x` of a
    radio group, one per option, stored as a tuple.

    Attributes:
        min_items (int): The fewest numbers allowed.
    """

    ITEM = Number()

    def __init__(self, min_items: int) -> None:
        """
        Initializes the rule.

        Args:
            min_items (int): The fewest numbers allowed.
        """
        super().__init__()
        self.min_items = min_items

    def check(self, value: Any, subject: str) -> tuple:
        """
        Checks that a value is a sequence of enough finite numbers.

        Args:
            value (Any): The given value.
            subject (str): What the value is, for errors.

        Returns:
            tuple: The numbers.

        Raises:
            InvalidInputError: If the value isn't a sequence other than a
                string or bytes, or an item isn't a number, which is also a
                `TypeError`, or the value has too few items, or an item isn't
                finite, which is also a `ValueError`.
        """
        if not _is_sequence(value):
            msg = (
                f"{subject} must be a list, tuple, or other sequence of "
                f"numbers, not {type_name(value)}."
            )
            raise InvalidInputTypeError(msg)
        if len(value) < self.min_items:
            msg = f"{subject} must have at least {self.min_items} items, not {len(value)}."
            raise InvalidInputValueError(msg)

        return tuple(
            self.ITEM.check(each, f"{subject} item {i}") for i, each in enumerate(value)
        )

    def json_schema(self) -> dict:
        """
        Describes the numbers as a JSON Schema array.

        Returns:
            dict: The schema.
        """
        return {
            "type": "array",
            "items": self.ITEM.json_schema(),
            "minItems": self.min_items,
        }


class Color(PropertyRule):
    """
    An RGB color, such as `font_color`: a tuple or list of three numbers from
    0 to 1, stored as a tuple. A rule with `alpha` also allows a fourth
    number, such as for a field's `bg_color`, where an alpha of 0 leaves the
    color out.

    Attributes:
        alpha (bool): Whether a fourth number, the alpha, is allowed.
    """

    COMPONENT = Number(0, 1)

    def __init__(self, alpha: bool = False) -> None:
        """
        Initializes the rule.

        Args:
            alpha (bool): Whether a fourth number, the alpha, is allowed.
                Defaults to False.
        """
        super().__init__()
        self.alpha = alpha

    def check(self, value: Any, subject: str) -> tuple:
        """
        Checks that a value is a color and gives it as a tuple.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            tuple: The color as a tuple, so changing an assigned list
                afterwards doesn't change the widget.

        Raises:
            InvalidInputError: If the value isn't a tuple or list, or a
                component isn't a number, which is also a `TypeError`, or the
                value doesn't have three components, or four with `alpha`,
                or a component isn't finite or is outside 0 to 1, which is
                also a `ValueError`.
        """
        count = "three or four" if self.alpha else "three"
        if not isinstance(value, (tuple, list)):
            msg = (
                f"{subject} must be a tuple or list of {count} numbers, "
                f"not {type_name(value)}."
            )
            raise InvalidInputTypeError(msg)
        if len(value) not in ((3, 4) if self.alpha else (3,)):
            msg = f"{subject} must have {count} components, not {len(value)}."
            raise InvalidInputValueError(msg)

        return tuple(
            self.COMPONENT.check(each, f"{subject} component {i}")
            for i, each in enumerate(value)
        )

    def json_schema(self) -> dict:
        """
        Describes the color as a JSON Schema array of components.

        Returns:
            dict: The schema.
        """
        return {
            "type": "array",
            "items": self.COMPONENT.json_schema(),
            "minItems": 3,
            "maxItems": 4 if self.alpha else 3,
        }


Choice = str | tuple[str, str]
"""One validated choice, with displayed text first and export value second."""


class Choices(PropertyRule):
    """
    Dropdown choices: a sequence other than a string, such as a list or tuple,
    whose items are strings or `(display, export)` pairs of strings, stored as
    a tuple of strings and tuples.

    Attributes:
        min_items (int): The fewest choices allowed, such as 1 for the
            options of a created dropdown, which selects its first option.
    """

    def __init__(self, min_items: int = 0) -> None:
        """
        Initializes the rule.

        Args:
            min_items (int): The fewest choices allowed. Defaults to 0.
        """
        super().__init__()
        self.min_items = min_items

    def check(self, value: Any, subject: str) -> tuple[Choice, ...]:
        """
        Checks that a value is a sequence of choices and gives it as a tuple.

        Args:
            value (Any): The assigned value.
            subject (str): What the value is, for errors.

        Returns:
            tuple[Choice, ...]: The choices, each a string or a tuple of two strings, so
                changing an assigned list or pair afterwards doesn't change
                the widget.

        Raises:
            InvalidInputError: If the value isn't a sequence other than a
                string or bytes, or a choice is neither a string nor such a
                sequence of strings, which is also a `TypeError`, or the
                value has fewer than `min_items` choices, or a pair doesn't
                have two items, which is also a `ValueError`.
        """
        if not _is_sequence(value):
            msg = (
                f"{subject} must be a list, tuple, or other sequence of "
                f"choices, not {type_name(value)}."
            )
            raise InvalidInputTypeError(msg)
        if len(value) < self.min_items:
            noun = "choice" if self.min_items == 1 else "choices"
            msg = f"{subject} must have at least {self.min_items} {noun}, not {len(value)}."
            raise InvalidInputValueError(msg)

        return tuple(
            self._check_choice(each, f"{subject} choice {i}")
            for i, each in enumerate(value)
        )

    @staticmethod
    def _check_choice(choice: Any, subject: str) -> Choice:
        """
        Checks one choice.

        Args:
            choice (Any): The choice.
            subject (str): What the choice is, for errors.

        Returns:
            Choice: The choice, a pair as a tuple.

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

        display, export = choice
        return display, export

    def json_schema(self) -> dict:
        """
        Describes the choices as a JSON Schema array of strings and pairs.

        Returns:
            dict: The schema.
        """
        result = {
            "type": "array",
            "items": {
                "anyOf": [
                    {"type": "string"},
                    {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "maxItems": 2,
                    },
                ]
            },
        }
        if self.min_items:
            result["minItems"] = self.min_items
        return result


FONT_RULES = {
    "font": String(),
    "font_size": Number(minimum=0),
    "font_color": Color(),
}
"""The rules of the font properties that text fields and dropdowns share."""
