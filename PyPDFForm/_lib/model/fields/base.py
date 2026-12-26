"""
The base class of the fields that `bulk_create_fields` creates.

`Field` is a dataclass of the arguments that every field shares. Each field
type extends it with its own, and `operations/prepare/` has the builder that
creates each type.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...core.rules.arguments import Arguments
from ...core.rules.properties import FieldName, Integer
from ..widgets.base import Widget as MiddlewareWidget

REQUIRED_FIELD_ARGUMENTS = frozenset({"name", "page_number", "x", "y"})
"""The arguments every field needs. Field types make their others nullable."""


@dataclass
class Field(Arguments):
    """
    Base dataclass for all PDF form fields.

    This class defines the common user-facing properties that all field definitions
    share before they are converted into renderable widget objects. Specific field
    types extend this class to add their unique creation and styling attributes.

    `bulk_create_fields` checks every argument by its rule in `ARGUMENT_RULES`
    before it creates any field. An argument that is also a property of the
    created field, such as `x` or `font_size`, uses the property's rule from
    `MIDDLEWARE`, the class of the created field's widget, which also names the
    field's type in errors, such as `Text field 'name'`.

    Attributes:
        name (str): The name of the form field. This is used to identify the
            field within the PDF document.
        page_number (int): The 1-based page number on which the field is located.
        x (float): The x-coordinate of the field's position on the page.
        y (float): The y-coordinate of the field's position on the page.
        required (bool | None): Indicates whether the field is required to be
            filled by the user. Defaults to None, meaning not explicitly set.
        tooltip (str | None): A tooltip message that appears when the user
            hovers over the field. Defaults to None.
        _widget_class (type | None): The builder that creates the field,
            instead of the one `operations/prepare/` gives its type. Defaults
            to None, for that one. It stays the seventh parameter, so each
            field type's own parameters keep their positions.
    """

    MIDDLEWARE = MiddlewareWidget
    ARGUMENT_RULES = {
        "name": FieldName(),
        "page_number": Integer(minimum=1),
        **{
            name: MiddlewareWidget.PROPERTY_RULES[name]
            for name in ("x", "y", "required", "tooltip")
        },
    }
    NULLABLE_ARGUMENTS = frozenset(ARGUMENT_RULES) - REQUIRED_FIELD_ARGUMENTS

    name: str
    page_number: int
    x: float
    y: float
    required: bool | None = None
    tooltip: str | None = None
    _widget_class: type | None = None

    def describe(self, index: int) -> str:
        """
        Describes the field for an error message by its type and name, or by
        its position when the name is empty.

        Args:
            index (int): The position of the field among those given to
                `bulk_create_fields`, which only an empty name needs.

        Returns:
            str: The description, such as `Text field 'name'`, or
                `Text field at index 0` for an empty name.
        """
        if self.name == "":
            return f"{self.MIDDLEWARE.__name__} field at index {index}"

        return f"{self.MIDDLEWARE.__name__} field '{self.name}'"
