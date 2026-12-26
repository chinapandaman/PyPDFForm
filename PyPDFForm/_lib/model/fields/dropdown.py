"""
This module defines the `DropdownField` and `DropdownWidget` classes, which are
used to represent and manipulate dropdown form fields within PDF documents.

The `DropdownField` class is a dataclass that encapsulates the properties of a
dropdown field, such as its options, dimensions, and styling.

The `DropdownWidget` class extends the base `TextWidget` class to provide
specific functionality for interacting with dropdown form fields in PDFs.
"""

from dataclasses import dataclass

from ...core.rules.properties import Number
from ...core.rules.sequences import Choice, Choices, Color
from ..widgets.dropdown import Dropdown, DropdownOption
from .base import REQUIRED_FIELD_ARGUMENTS, Field, Widget
from .text import TextWidget


class DropdownWidget(TextWidget):
    """
    Represents a dropdown widget in a PDF form.

    Inherits from the base TextWidget class and replaces text-field creation with
    ReportLab's choice-field path. The first option's export value is used as the
    initial value.

    Attributes:
        NONE_DEFAULTS (list): A list of parameters that default to None.
        ACRO_FORM_FUNC (str): The name of the AcroForm function to use for
            creating the dropdown.
    """

    NONE_DEFAULTS = []
    ACRO_FORM_FUNC = "_textfield"

    def __init__(
        self,
        name: str,
        page_number: int,
        x: float,
        y: float,
        **kwargs,
    ) -> None:
        """
        Initializes a DropdownWidget object.

        The text field parameter set is reused except `max_length`, and the
        required `options` parameter is added before the widget is configured as
        a choice field.

        Args:
            name (str): Name of the widget.
            page_number (int): Page number of the widget.
            x (float): X coordinate of the widget.
            y (float): Y coordinate of the widget.
            **kwargs: Additional keyword arguments.
        """
        # Override the inherited USER_PARAMS for this instance.
        # pylint: disable-next=invalid-name
        self.USER_PARAMS = super().USER_PARAMS[:-1] + [
            ("options", "options"),
        ]
        super().__init__(name, page_number, x, y, **kwargs)
        self.acro_form_params["wkind"] = "choice"
        # ReportLab fails on an empty string value; a one-item list selects the
        # option by its export value, including an empty one.
        self.acro_form_params["value"] = [
            DropdownOption.from_choice(self.acro_form_params["options"][0]).export
        ]


@dataclass
class DropdownField(Field):
    """
    Represents a dropdown field in a PDF document.

    This dataclass extends the `Field` base class and defines the specific
    attributes that can be configured for a dropdown selection field.

    Attributes:
        _widget_class (type[Widget]): The widget class associated with this field type.
        options (list[Choice] | None): A list of options
            available in the dropdown, at least one, which is selected. Each
            option can be a string, using the same display and export value,
            or a tuple of strings (display value, export value).
        width (float | None): The width of the dropdown field.
        height (float | None): The height of the dropdown field.
        font (str | None): The font to use for the dropdown text.
        font_size (float | None): The font size for the dropdown text.
        font_color (tuple[float, ...] | None): The color of the font as an RGB or RGBA tuple.
        bg_color (tuple[float, ...] | None): The background color of the dropdown field.
        border_color (tuple[float, ...] | None): The color of the dropdown's border.
        border_width (float | None): The width of the dropdown's border.
    """

    MIDDLEWARE = Dropdown
    ARGUMENT_RULES = {
        **Field.ARGUMENT_RULES,
        "options": Choices(min_items=1),
        **{
            name: Dropdown.PROPERTY_RULES[name]
            for name in ("width", "height", "font", "font_size", "font_color")
        },
        "bg_color": Color(alpha=True),
        "border_color": Color(alpha=True),
        "border_width": Number(minimum=0),
    }
    NULLABLE_ARGUMENTS = (
        frozenset(ARGUMENT_RULES) - REQUIRED_FIELD_ARGUMENTS - {"options"}
    )

    _widget_class: type[Widget] = DropdownWidget

    options: list[Choice] | None = None
    width: float | None = None
    height: float | None = None
    # pylint: disable=R0801
    font: str | None = None
    font_size: float | None = None
    font_color: tuple[float, ...] | None = None
    bg_color: tuple[float, ...] | None = None
    border_color: tuple[float, ...] | None = None
    border_width: float | None = None
