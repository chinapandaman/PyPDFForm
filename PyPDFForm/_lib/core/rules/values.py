"""
Rules for the values widgets are filled with.

Each widget has a rule for the values it is filled with, its `value_rule`,
which checks a value given to `fill` or assigned to the widget's `value`.
"""

from abc import ABC
from collections.abc import Sequence
from typing import Any

from ..errors import InvalidInputTypeError, InvalidInputValueError
from .properties import (
    BinarySource,
    Boolean,
    PropertyRule,
    describe_number,
    is_finite_number,
    type_name,
)


class ValueRule(PropertyRule, ABC):
    """
    Checks a value a widget is filled with, through `fill` or its `value`.

    Each widget gives its rule as `value_rule`, made from the widget's current
    state, such as a text field's maximum length, and its JSON Schema is the
    widget's part of `PdfWrapper.schema`. Unlike a property rule, `check` is
    given the field, such as `Text field 'test'`, as `field_label` describes
    it, and its errors start with it. None, which leaves the value as it is,
    is handled by the widget, whose schema adds it, as `nullable` does.
    Values read from the PDF aren't checked.
    """


class CheckboxValue(ValueRule):
    """
    A checkbox's value: True to check it or False to uncheck it.
    """

    RULE = Boolean()

    def check(self, value: Any, subject: str) -> bool:
        """
        Checks that a value is a boolean.

        Args:
            value (Any): The value.
            subject (str): The field, for errors.

        Returns:
            bool: The value.

        Raises:
            InvalidInputError: If the value isn't a boolean, such as `1` or
                `"yes"`. It is also a `TypeError`.
        """
        return self.RULE.check(value, f"{subject} value")

    def json_schema(self) -> dict:
        """
        Describes a boolean as JSON Schema.

        Returns:
            dict: The schema.
        """
        return self.RULE.json_schema()


# integers a float can hold have at most this many digits
_FLOAT_DIGITS = 309


class TextValue(ValueRule):
    """
    A text field's value: a string, or a finite integer or float, written as
    its text.

    With a maximum length, the text can't be longer, and a number must be an
    integer, since how many characters a float's text has isn't predictable,
    so a float needs to be given as a string.

    Attributes:
        max_length (int | None): The field's maximum length, or None.
    """

    def __init__(self, max_length: int | None = None) -> None:
        """
        Initializes the rule.

        Args:
            max_length (int | None): The field's maximum length, or None.
                Defaults to None.
        """
        super().__init__()
        self.max_length = max_length

    def check(self, value: Any, subject: str) -> Any:
        """
        Checks a text field's value.

        Args:
            value (Any): The value.
            subject (str): The field, for errors.

        Returns:
            Any: The value.

        Raises:
            InvalidInputError: If the value is neither a string nor a number,
                such as a boolean, bytes, or a list, or is a float when the
                field has a maximum length, which is also a `TypeError`, or
                is a number that isn't finite, or its text is longer than the
                maximum length, which is also a `ValueError`.
        """
        subject = f"{subject} value"
        if not isinstance(value, str):
            types = (int,) if self.max_length is not None else (int, float)
            if isinstance(value, bool) or not isinstance(value, types):
                described = (
                    "a string or an integer, since the field has a maximum length"
                    if self.max_length is not None
                    else "a string, integer, or float"
                )
                msg = f"{subject} must be {described}, not {type_name(value)}."
                raise InvalidInputTypeError(msg)
            if not is_finite_number(value):
                msg = f"{subject} must be finite, not {describe_number(value)}."
                raise InvalidInputValueError(msg)
        if self.max_length is not None and len(str(value)) > self.max_length:
            msg = (
                f"{subject} must have at most {self.max_length} characters, "
                f"not {len(str(value))}."
            )
            raise InvalidInputValueError(msg)

        return value

    def json_schema(self) -> dict:
        """
        Describes a text field's value as JSON Schema.

        Returns:
            dict: `{"type": ["string", "number"]}` without a maximum length;
                with one, a string of at most that many characters or an
                integer whose text has at most that many.
        """
        if self.max_length is None:
            return {"type": ["string", "number"]}

        integer: dict = {"type": "integer"}
        # the integers a float can hold all fit a longer maximum length
        if self.max_length <= _FLOAT_DIGITS:
            integer["minimum"] = -(10 ** (self.max_length - 1) - 1)
            integer["maximum"] = 10**self.max_length - 1
        return {"anyOf": [{"type": "string", "maxLength": self.max_length}, integer]}


class Selection(ValueRule):
    """
    A radio group's or dropdown's value: the index of an option, and for a
    dropdown also a string, its displayed text or export value or a new
    option.

    Attributes:
        number_of_options (int): How many options there are.
        strings (bool): Whether strings are accepted, as for a dropdown.
        unselectable (tuple): The indices of options that can't be selected,
            which the JSON Schema leaves out, listing the others. Selecting
            one is rejected when filling, as an unsupported feature.
        ambiguous (tuple): The strings that match options that differ,
            which the JSON Schema leaves out. Selecting one is rejected when
            the option is looked up.
    """

    def __init__(
        self,
        number_of_options: int,
        strings: bool = False,
        unselectable: Sequence[int] = (),
        ambiguous: Sequence[str] = (),
    ) -> None:
        """
        Initializes the rule.

        Args:
            number_of_options (int): How many options there are.
            strings (bool): Whether strings are accepted. Defaults to False.
            unselectable (Sequence[int]): The indices of options that can't
                be selected. Defaults to none.
            ambiguous (Sequence[str]): The strings that match options that
                differ. Defaults to none.
        """
        super().__init__()
        self.number_of_options = number_of_options
        self.strings = strings
        self.unselectable = tuple(unselectable)
        self.ambiguous = tuple(ambiguous)

    def check(self, value: Any, subject: str) -> Any:
        """
        Checks a selection.

        Args:
            value (Any): The value.
            subject (str): The field, for errors.

        Returns:
            Any: The value.

        Raises:
            InvalidInputError: If the value isn't an integer, or a string
                where those are accepted, such as `1.0` or `True`, which is
                also a `TypeError`, or is an index outside the options, which
                is also a `ValueError`.
        """
        if self.strings and isinstance(value, str):
            return value
        if isinstance(value, bool) or not isinstance(value, int):
            described = "an integer or a string" if self.strings else "an integer"
            msg = f"{subject} value must be {described}, not {type_name(value)}."
            raise InvalidInputTypeError(msg)
        self.check_index(value, subject)

        return value

    def check_index(self, value: int, subject: str) -> None:
        """
        Checks that an index is one of the options.

        Args:
            value (int): The index.
            subject (str): The field, for errors.

        Raises:
            InvalidInputError: If it isn't. It is also a `ValueError`.
        """
        if not 0 <= value < self.number_of_options:
            msg = (
                f"{subject}: Choice index {value} must satisfy "
                f"0 <= index < {self.number_of_options}."
            )
            raise InvalidInputValueError(msg)

    def index_schema(self) -> dict:
        """
        Describes the indices that can be selected as JSON Schema.

        Returns:
            dict: The schema. Without options, it accepts no integer. With
                options that can't be selected, it lists the ones that can.
        """
        if self.number_of_options <= 0:
            return {"type": "integer", "not": {}}
        if self.unselectable:
            return {
                "type": "integer",
                "enum": [
                    each
                    for each in range(self.number_of_options)
                    if each not in self.unselectable
                ],
            }
        return {
            "type": "integer",
            "minimum": 0,
            "maximum": self.number_of_options - 1,
        }

    def string_schema(self) -> dict:
        """
        Describes the strings that select an option as JSON Schema.

        Returns:
            dict: The schema of a string other than the ambiguous ones.
        """
        result: dict = {"type": "string"}
        if self.ambiguous:
            result["not"] = {"enum": sorted(self.ambiguous)}
        return result

    def json_schema(self) -> dict:
        """
        Describes a selection as JSON Schema.

        Returns:
            dict: The index schema, or for strings, either schema.
        """
        if not self.strings:
            return self.index_schema()
        return {"anyOf": [self.index_schema(), self.string_schema()]}


class ImageValue(ValueRule):
    """
    An image or signature field's value: the image as bytes, a path to a file
    with it, or an object with a `read` method, such as an open file.

    Only the type is checked here. The image is read when the field is
    filled, where a path that can't be opened, or data that isn't an image,
    is rejected.
    """

    RULE = BinarySource()

    def check(self, value: Any, subject: str) -> Any:
        """
        Checks that a value is bytes, a path, or a readable object.

        Args:
            value (Any): The value.
            subject (str): The field, for errors.

        Returns:
            Any: The value.

        Raises:
            InvalidInputError: If the value is none of these. It is also a
                `TypeError`.
        """
        return self.RULE.check(value, f"{subject} value")

    def json_schema(self) -> dict:
        """
        Describes an image path, which is what JSON holds, as JSON Schema.

        Returns:
            dict: The schema.
        """
        return self.RULE.json_schema()
