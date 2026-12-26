"""
Rules for the values of widget properties, and what the other rules share.

Each middleware widget class declares a rule for each property it hooks, in
`PROPERTY_RULES`. A rule checks a value assigned to the property before the
widget changes, and gives the value to store, so a widget holds only values
its PDF stores and reads back the same way. A value of the wrong type is an
`InvalidInputError` that is also a `TypeError`, and a value of the right type
that is out of range, not finite, or of the wrong length is one that is also a
`ValueError`. `None` is handled by the widget, not by the rules.

Every rule also describes the values it accepts as JSON Schema, through
`json_schema`, so the CLI's schemas and `PdfWrapper.schema` are made from the
rules rather than written separately. JSON Schema can't say that a number is
finite, which every rule requires, so the CLI checks that when it validates
its input, as `is_finite_number` describes.

This module has the rules for single values. `sequences` has the rules for
sequences, such as colors, `values` the rules for the values widgets are
filled with, and `arguments` the rules for placement arguments.
"""

from abc import ABC, abstractmethod
from math import isfinite
from os import PathLike
from typing import Any

from ..errors import InvalidInputTypeError, InvalidInputValueError
from ..inputs import readable


def type_name(value: Any) -> str:
    """
    Names the type of a value for an error message.

    Args:
        value (Any): The value.

    Returns:
        str: The name of its type, such as `str`.
    """
    return type(value).__name__


def is_finite_number(value: Any) -> bool:
    """
    Checks whether a value is a number that every numeric rule accepts.

    It is an integer or float other than a boolean that is finite, and an
    integer is small enough for a float to hold, since PyPDFForm and the
    libraries it uses compute with floats. JSON Schema can't express this, so
    the CLI uses this function as the meaning of its `number` type.

    Args:
        value (Any): The value.

    Returns:
        bool: True for such a number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return isfinite(value)
    # an integer too large for a float
    except OverflowError:
        return False


def describe_number(value: int | float) -> str:
    """
    Describes a number that isn't finite for an error message.

    Args:
        value (int | float): An infinite or NaN float, or an integer too
            large for a float, whose digits aren't printed.

    Returns:
        str: The description, such as `inf` or `an integer too large for a float`.
    """
    if isinstance(value, int):
        return "an integer too large for a float"
    return repr(value)


def nullable(schema: dict) -> dict:
    """
    Gives a JSON Schema that also accepts null.

    Args:
        schema (dict): A schema as the rules give it, with a `type` or an
            `anyOf`.

    Returns:
        dict: A copy that also accepts null: an `anyOf` gets a null branch,
            a schema that accepts nothing, such as the index of a radio group
            without options, becomes null's, and otherwise the `type` also
            accepts null and an `enum` also lists it.
    """
    if "anyOf" in schema:
        return {**schema, "anyOf": [*schema["anyOf"], {"type": "null"}]}
    if schema.get("not") == {}:
        return {"type": "null"}
    result = dict(schema)
    types = result["type"] if isinstance(result["type"], list) else [result["type"]]
    result["type"] = [*types, "null"]
    if "enum" in result:
        result["enum"] = [*result["enum"], None]
    return result


class PropertyRule(ABC):
    """
    Checks a value assigned to a widget property.

    Subclasses implement `check` and `json_schema`.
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

    @abstractmethod
    def json_schema(self) -> dict:
        """
        Describes the values the rule accepts as JSON Schema.

        A value the schema accepts passes `check`, as far as JSON can hold
        it, and one it rejects doesn't, except that the schema doesn't
        require numbers to be finite, as the module describes.

        Returns:
            dict: The schema, with a `type`.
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
            msg = f"{subject} must be True or False, not {type_name(value)}."
            raise InvalidInputTypeError(msg)

        return value

    def json_schema(self) -> dict:
        """
        Describes a boolean as JSON Schema.

        Returns:
            dict: The schema.
        """
        return {"type": "boolean"}


class Number(PropertyRule):
    """
    A property that is a finite integer or float, such as `font_size`.

    Booleans aren't numbers here, although `bool` subclasses `int`.

    Attributes:
        minimum (float | None): The smallest value allowed, or None.
        maximum (float | None): The largest value allowed, or None. A rule
            with a maximum also has a minimum.
        exclusive_minimum (float | None): A value that every value must be
            greater than, or None. A rule with one has no other limit.
    """

    TYPES = (int, float)
    TYPE_DESCRIPTION = "an integer or float"
    JSON_TYPE = "number"

    def __init__(
        self,
        minimum: float | None = None,
        maximum: float | None = None,
        *,
        exclusive_minimum: float | None = None,
    ) -> None:
        """
        Initializes the rule.

        Args:
            minimum (float | None): The smallest value allowed, or None for no
                limit. Defaults to None.
            maximum (float | None): The largest value allowed, or None for no
                limit, which requires a minimum. Defaults to None.
            exclusive_minimum (float | None): A value that every value must be
                greater than, or None for no such limit. Defaults to None.
        """
        super().__init__()
        self.minimum = minimum
        self.maximum = maximum
        self.exclusive_minimum = exclusive_minimum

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
                finite, as `is_finite_number` describes, or is out of range,
                which is also a `ValueError`.
        """
        # bool subclasses int, so the type check alone would accept booleans
        if isinstance(value, bool) or not isinstance(value, self.TYPES):
            msg = f"{subject} must be {self.TYPE_DESCRIPTION}, not {type_name(value)}."
            raise InvalidInputTypeError(msg)
        if not is_finite_number(value):
            msg = f"{subject} must be finite, not {describe_number(value)}."
            raise InvalidInputValueError(msg)
        if not self._in_range(value):
            msg = f"{subject} must be {self._describe_range()}, not {value!r}."
            raise InvalidInputValueError(msg)

        return value

    def json_schema(self) -> dict:
        """
        Describes the number and its range as JSON Schema.

        Returns:
            dict: The schema, such as `{"type": "number", "minimum": 0}`.
        """
        result: dict = {"type": self.JSON_TYPE}
        if self.minimum is not None:
            result["minimum"] = self.minimum
        if self.maximum is not None:
            result["maximum"] = self.maximum
        if self.exclusive_minimum is not None:
            result["exclusiveMinimum"] = self.exclusive_minimum
        return result

    def _in_range(self, value: int | float) -> bool:
        """
        Checks a number against the limits of the rule.

        Args:
            value (int | float): The number.

        Returns:
            bool: Whether the number is within every limit.
        """
        if self.minimum is not None and value < self.minimum:
            return False
        if self.maximum is not None and value > self.maximum:
            return False
        return self.exclusive_minimum is None or value > self.exclusive_minimum

    def _describe_range(self) -> str:
        """
        Describes the allowed range for an error message.

        Returns:
            str: The range, such as `at least 1`, `from 0 to 2`, or
                `greater than 0`.
        """
        if self.exclusive_minimum is not None:
            return f"greater than {self.exclusive_minimum}"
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
    JSON_TYPE = "integer"


class Page(Integer):
    """
    A 1-based page number of the PDF an operation changes.

    An operation creates this rule with the number of pages its PDF has, so
    a page the PDF doesn't have is rejected rather than skipped.
    """

    def __init__(self, page_count: int) -> None:
        """
        Initializes the rule.

        Args:
            page_count (int): The number of pages of the PDF.
        """
        super().__init__(1, page_count)
        self.page_count = page_count

    def _describe_range(self) -> str:
        """
        Describes the pages of the PDF for an error message.

        Returns:
            str: The pages, such as `a page of the PDF, from 1 to 3`.
        """
        if self.page_count < 1:
            return "a page of the PDF, which has no pages"
        return f"a page of the PDF, from 1 to {self.page_count}"


class OneOf(PropertyRule):
    """
    An argument that is one of a set of strings, such as a checkbox's
    `button_style`.

    Attributes:
        values (tuple): The strings allowed, in the order errors list them.
    """

    def __init__(self, *values: str) -> None:
        """
        Initializes the rule.

        Args:
            *values (str): The strings allowed.
        """
        super().__init__()
        self.values = values

    def check(self, value: Any, subject: str) -> str:
        """
        Checks that a value is one of the allowed strings.

        Args:
            value (Any): The given value.
            subject (str): What the value is, for errors.

        Returns:
            str: The value.

        Raises:
            InvalidInputError: If the value isn't a string, which is also a
                `TypeError`, or isn't one of the allowed strings, which is
                also a `ValueError`.
        """
        if not isinstance(value, str):
            msg = f"{subject} must be a string, not {type_name(value)}."
            raise InvalidInputTypeError(msg)
        if value not in self.values:
            allowed = [repr(each) for each in self.values]
            described = (
                " or ".join(allowed)
                if len(allowed) < 3
                else f"{', '.join(allowed[:-1])}, or {allowed[-1]}"
            )
            msg = f"{subject} must be one of {described}, not {value!r}."
            raise InvalidInputValueError(msg)

        return value

    def json_schema(self) -> dict:
        """
        Describes the allowed strings as JSON Schema.

        Returns:
            dict: The schema, with an `enum`.
        """
        return {"type": "string", "enum": list(self.values)}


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
            msg = f"{subject} must be a string, not {type_name(value)}."
            raise InvalidInputTypeError(msg)

        return value

    def json_schema(self) -> dict:
        """
        Describes a string as JSON Schema.

        Returns:
            dict: The schema.
        """
        return {"type": "string"}


class FieldName(String):
    """
    The name a field is created or renamed with: a string that isn't empty,
    since a field with an empty name has no key.
    """

    def check(self, value: Any, subject: str) -> str:
        """
        Checks that a value is a string that isn't empty.

        Args:
            value (Any): The given value.
            subject (str): What the value is, for errors.

        Returns:
            str: The value.

        Raises:
            InvalidInputError: If the value isn't a string, which is also a
                `TypeError`, or is empty, which is also a `ValueError`.
        """
        value = super().check(value, subject)
        if not value:
            msg = f"{subject} must not be empty."
            raise InvalidInputValueError(msg)

        return value

    def json_schema(self) -> dict:
        """
        Describes a string that isn't empty as JSON Schema.

        Returns:
            dict: The schema.
        """
        return {"type": "string", "minLength": 1}


class Script(String):
    """
    A JavaScript property: the script, a path to a file with it, or an object
    with a `read` method, such as an open file.

    JSON holds only the first two, so its JSON Schema is a string's.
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
                f"not {type_name(value)}."
            )
            raise InvalidInputTypeError(msg)

        return value


class BinarySource(String):
    """
    Binary data, such as an image: bytes, a path to a file with it, or an
    object with a `read` method, such as an open file.

    Only the type is checked. A path that doesn't exist, or data that isn't
    what the argument needs, fails when the data is used. JSON holds only a
    path, so its JSON Schema is a string's.
    """

    def check(self, value: Any, subject: str) -> Any:
        """
        Checks that a value is bytes, a path, or a readable object.

        Args:
            value (Any): The given value.
            subject (str): What the value is, for errors.

        Returns:
            Any: The value.

        Raises:
            InvalidInputError: If the value is none of these. It is also a
                `TypeError`.
        """
        if not isinstance(value, (bytes, str, PathLike)) and not readable(value):
            msg = (
                f"{subject} must be bytes, a file path, or a readable file "
                f"object, not {type_name(value)}."
            )
            raise InvalidInputTypeError(msg)

        return value
