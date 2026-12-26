"""
Rules for the arguments of objects that an operation places on a page.

The fields, annotations, and raw elements that an operation places on a page
declare a rule for each argument in `ARGUMENT_RULES`, through `Arguments`. An
argument that is also a widget property uses the property's rule. The
operation checks every argument of every object it is given before the PDF
changes, as `check_placements` describes. The scalar arguments of other
operations, such as `fill`'s `readonly`, have rules too.
"""

from collections.abc import Callable, Mapping
from copy import copy
from inspect import Parameter, signature
from typing import Any

from ..errors import InvalidInputTypeError
from .properties import Integer, Number, Page, nullable, type_name
from .sequences import Color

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
    msg = f"{subject} must be a list, tuple, or other iterable, not {type_name(items)}."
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
            msg = (
                f"{subject} item {i} must be {kind_description}, not {type_name(each)}."
            )
            raise InvalidInputTypeError(msg)
        if pages is None:
            pages = page_count()
        checked.append(each.check_arguments(i, pages))

    return checked
