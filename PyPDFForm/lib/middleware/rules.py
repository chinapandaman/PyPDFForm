# -*- coding: utf-8 -*-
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
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from copy import copy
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
        exclusive_minimum (float | None): A value that every value must be
            greater than, or None. A rule with one has no other limit.
    """

    TYPES = (int, float)
    TYPE_DESCRIPTION = "an integer or float"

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
        if not self._in_range(value):
            msg = f"{subject} must be {self._describe_range()}, not {value!r}."
            raise InvalidInputValueError(msg)

        return value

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


class BinarySource(PropertyRule):
    """
    Binary data, such as an image: bytes, a path to a file with it, or an
    object with a `read` method, such as an open file.

    Only the type is checked. A path that doesn't exist, or data that isn't
    what the argument needs, fails when the data is used.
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


class Arguments:
    """
    Declares and checks the arguments of an object that an operation places
    on a page, such as a field given to `bulk_create_fields`.

    Each subclass declares its arguments as data, so the CLI schemas can be
    checked against them. An argument that is also a widget property uses
    the property's rule.

    Attributes:
        ARGUMENT_RULES (dict): The rule that checks each argument, by name.
        NULLABLE_ARGUMENTS (frozenset): Arguments that can be None, which
            leaves them at their default or out of the PDF.
        PAGE_ARGUMENTS (frozenset): Arguments that are 1-based page numbers,
            which must be pages of the PDF, such as `page_number`.
    """

    ARGUMENT_RULES = {}
    NULLABLE_ARGUMENTS = frozenset()
    PAGE_ARGUMENTS = frozenset({"page_number"})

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
