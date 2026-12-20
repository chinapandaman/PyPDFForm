# -*- coding: utf-8 -*-
# pyright: reportArgumentType=error, reportIndexIssue=error
# pyright: reportAttributeAccessIssue=error
"""
Rules for the values of widget properties and of placement arguments.

Each middleware widget class declares a rule for each property it hooks, in
`PROPERTY_RULES`. A rule checks a value assigned to the property before the
widget changes, and gives the value to store, so a widget holds only values
its PDF stores and reads back the same way. A value of the wrong type is an
`InvalidInputError` that is also a `TypeError`, and a value of the right type
that is out of range, not finite, or of the wrong length is one that is also a
`ValueError`. `None` is handled by the widget, not by the rules.

The fields, annotations, and raw elements that an operation places on a page
declare a rule for each argument in `ARGUMENT_RULES`, through `Arguments`. An
argument that is also a widget property uses the property's rule. The
operation checks every argument of every object it is given before the PDF
changes, as `check_placements` describes.

Each widget also has a rule for the values it is filled with, its
`value_rule`, and the scalar arguments of other operations, such as `fill`'s
`readonly`, have rules too.

Every rule also describes the values it accepts as JSON Schema, through
`json_schema`, so the CLI's schemas and `PdfWrapper.schema` are made from the
rules rather than written separately. JSON Schema can't say that a number is
finite, which every rule requires, so the CLI checks that when it validates
its input, as `is_finite_number` describes.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from inspect import Parameter, signature
from math import isfinite
from os import PathLike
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


def _describe_number(value: int | float) -> str:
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
            msg = f"{subject} must be True or False, not {_type_name(value)}."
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
            msg = f"{subject} must be {self.TYPE_DESCRIPTION}, not {_type_name(value)}."
            raise InvalidInputTypeError(msg)
        if not is_finite_number(value):
            msg = f"{subject} must be finite, not {_describe_number(value)}."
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
            msg = f"{subject} must be a string, not {_type_name(value)}."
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
                f"numbers, not {_type_name(value)}."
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
                f"not {_type_name(value)}."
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
                f"object, not {_type_name(value)}."
            )
            raise InvalidInputTypeError(msg)

        return value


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
                f"not {_type_name(value)}."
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
                f"choices, not {_type_name(value)}."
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
                msg = f"{subject} must be {described}, not {_type_name(value)}."
                raise InvalidInputTypeError(msg)
            if not is_finite_number(value):
                msg = f"{subject} must be finite, not {_describe_number(value)}."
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
            msg = f"{subject} value must be {described}, not {_type_name(value)}."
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


SHAPE_COLORS = {"color": Color(), "fill_color": Color()}
BOX_ARGUMENTS = {
    "page_number": Integer(minimum=1),
    "x": Number(),
    "y": Number(),
    "width": Number(minimum=0),
    "height": Number(minimum=0),
}


class Arguments:
    """
    Declares and checks the arguments of an object that an operation places
    on a page, such as a field given to `bulk_create_fields`.

    Each subclass declares its arguments as data, which `json_schema` turns
    into the JSON Schema the CLI validates its input against. An argument
    that is also a widget property uses the property's rule.

    Attributes:
        ARGUMENT_RULES (dict): The rule that checks each argument, by name.
        NULLABLE_ARGUMENTS (frozenset): Arguments that can be None, which
            leaves them at their default or out of the PDF.
        PAGE_ARGUMENTS (frozenset): Arguments that are 1-based page numbers,
            which must be pages of the PDF, such as `page_number`.
        SCHEMA_CONDITIONS (tuple): JSON Schema that `check_combination`
            requires too, such as that a comb text field has a maximum
            length, for `json_schema`.
    """

    ARGUMENT_RULES = {}
    NULLABLE_ARGUMENTS = frozenset()
    PAGE_ARGUMENTS = frozenset({"page_number"})
    SCHEMA_CONDITIONS = ()

    @classmethod
    def required_arguments(cls) -> list:
        """
        Gives the arguments that must be given.

        They are those without a default, and those whose default is None
        but can't be None, such as a dropdown's `options`.

        Returns:
            list: Their names, in the order the rules declare them.
        """
        parameters = signature(cls).parameters
        return [
            name
            for name in cls.ARGUMENT_RULES
            if parameters[name].default is Parameter.empty
            or (parameters[name].default is None and name not in cls.NULLABLE_ARGUMENTS)
        ]

    @classmethod
    def json_schema(cls, page_count: int) -> dict:
        """
        Describes the arguments as the JSON Schema of an object.

        Each argument has its rule's schema, which also accepts null if the
        argument is nullable, and a page argument the pages of the PDF. The
        required arguments are required, other properties aren't allowed, and
        `SCHEMA_CONDITIONS` apply too.

        Args:
            page_count (int): The number of pages of the PDF.

        Returns:
            dict: The schema.
        """
        properties = {}
        for name, rule in cls.ARGUMENT_RULES.items():
            schema = (
                Page(page_count) if name in cls.PAGE_ARGUMENTS else rule
            ).json_schema()
            properties[name] = (
                nullable(schema) if name in cls.NULLABLE_ARGUMENTS else schema
            )

        result = {
            "type": "object",
            "properties": properties,
            "required": cls.required_arguments(),
            "additionalProperties": False,
        }
        if cls.SCHEMA_CONDITIONS:
            result["allOf"] = list(cls.SCHEMA_CONDITIONS)
        return result

    def describe(self, index: int) -> str:
        """
        Describes the object for an error message.

        Args:
            index (int): The position of the object among those given to the
                operation.

        Returns:
            str: The description, such as `TextAnnotation at index 1`.
        """
        return f"{type(self).__name__} at index {index}"

    def check_arguments(self, index: int, page_count: int) -> Any:
        """
        Checks every argument of the object and gives a checked copy of it.

        Each argument is checked by its rule, or as a page of the PDF if it is
        a page argument. None is accepted only for nullable arguments. The
        copy holds each value as its rule gives it, such as a list of choices
        as a tuple, so the operation uses the values that were checked, even
        if the object changes afterwards.

        Args:
            index (int): The position of the object among those given to the
                operation.
            page_count (int): The number of pages of the PDF.

        Returns:
            Any: The checked copy, of the object's type.

        Raises:
            InvalidInputError: If an argument isn't allowed. The error names
                the object and the argument.
        """
        subject = self.describe(index)
        page = Page(page_count)
        checked = copy(self)
        for name, rule in self.ARGUMENT_RULES.items():
            value = getattr(self, name)
            argument = f"{subject} argument '{name}'"
            if value is None:
                if name not in self.NULLABLE_ARGUMENTS:
                    msg = f"{argument} cannot be None."
                    raise InvalidInputTypeError(msg)
            else:
                checker = page if name in self.PAGE_ARGUMENTS else rule
                setattr(checked, name, checker.check(value, argument))

        checked.check_combination(subject)
        return checked

    def check_combination(self, subject: str) -> None:
        """
        Checks arguments whose allowed values depend on each other.

        Each argument has already passed its rule. The base class has no such
        arguments; subclasses that do override this.

        Args:
            subject (str): What the object is, for errors, as `describe`
                gives it.
        """


def check_placements(
    items: Any,
    kinds: Any,
    subject: str,
    kind_description: str,
    page_count: Callable[[], int],
) -> list:
    """
    Checks the objects given to an operation that places them on pages.

    Each object is checked as the iterable gives it, and a checked copy is
    kept, as `Arguments.check_arguments` describes, so a generator that
    changes and gives the same object again places it as it was each time.
    Every object is checked before the operation changes anything, so a
    sequence with one bad object places none of them.

    Args:
        items (Any): The objects, such as a list of fields. Anything `iter`
            accepts but a string, bytes, or a mapping is accepted.
        kinds (Any): The types each object can be, such as `FieldTypes`.
        subject (str): What the argument is, for errors, such as
            `bulk_create_fields argument 'fields'`.
        kind_description (str): What each object must be, for errors, such as
            `a field, such as Fields.TextField`.
        page_count (Callable[[], int]): Gives the number of pages of the PDF.
            It is called only when there are objects.

    Returns:
        list: The checked copies of the objects.

    Raises:
        InvalidInputError: If the argument isn't such an iterable, an object
            isn't of a type in `kinds`, or an argument of an object isn't
            allowed.
    """
    msg = (
        f"{subject} must be a list, tuple, or other iterable, not {_type_name(items)}."
    )
    if isinstance(items, (str, bytes, bytearray, Mapping)):
        raise InvalidInputTypeError(msg)
    try:
        iterator = iter(items)
    except TypeError as error:
        raise InvalidInputTypeError(msg) from error

    checked = []
    pages = None
    for i, each in enumerate(iterator):
        if not isinstance(each, kinds):
            msg = f"{subject} item {i} must be {kind_description}, not {_type_name(each)}."
            raise InvalidInputTypeError(msg)
        if pages is None:
            pages = page_count()
        checked.append(each.check_arguments(i, pages))

    return checked
