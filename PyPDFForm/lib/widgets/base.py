# -*- coding: utf-8 -*-
"""
This module defines the base classes for all form fields and widgets in PyPDFForm.

It provides a foundational structure for representing and interacting with
different types of PDF form elements, such as text fields, checkboxes,
and radio buttons.

Classes:
    - `Field`: A dataclass representing the common properties of a PDF form field.
    - `Widget`: A base class for all widget implementations, providing core
      functionality for rendering and manipulation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from ..middleware.base import Widget as MiddlewareWidget
from ..middleware.rules import Arguments, FieldName, Integer
from ..pypdf_adapter import read_pdf
from ..pypdf_drawing import drawing_size
from ..reportlab_drawing import field_color, field_page

REQUIRED_FIELD_ARGUMENTS = frozenset({"name", "page_number", "x", "y"})
"""The arguments every field needs. Field types make their others nullable."""


class Widget:
    """
    Base class for all widgets in PyPDFForm.

    This class provides a common interface for creating different types of form
    fields. It maps public field parameters to ReportLab AcroForm parameters,
    converts color tuples to ReportLab colors, captures hook parameters that must
    be applied after creation, and provides methods for rendering widgets onto
    page watermark PDFs.

    Attributes:
        USER_PARAMS (list): List of user-defined parameters for the widget.
        COLOR_PARAMS (list): List of color-related parameters for the widget.
        ALLOWED_HOOK_PARAMS (list): List of allowed hook parameters for the widget.
        NONE_DEFAULTS (list): List of parameters that default to None.
        ACRO_FORM_FUNC (str): Name of the AcroForm function to use for rendering the widget.
    """

    USER_PARAMS = []
    COLOR_PARAMS = []
    ALLOWED_HOOK_PARAMS = []
    NONE_DEFAULTS = []
    ACRO_FORM_FUNC = ""

    def __init__(
        self,
        name: str,
        page_number: int,
        x: float | List[float],
        y: float | List[float],
        **kwargs,
    ) -> None:
        """
        Initializes a Widget object.

        This method sets up the widget's page, name, coordinates, AcroForm
        parameter dictionary, and deferred hook parameters. User-facing keyword
        arguments are copied into ReportLab parameter names according to
        `USER_PARAMS`; configured color parameters are converted to `Color`.

        Args:
            name (str): Name of the widget.
            page_number (int): Page number of the widget.
            x (float | List[float]): X coordinate(s) of the widget. Can be a single float or a
                list of floats.
            y (float | List[float]): Y coordinate(s) of the widget. Can be a single float or a
                list of floats.
            **kwargs: Additional keyword arguments for customizing the widget.

        Returns:
            None
        """
        super().__init__()
        self.page_number = page_number
        self.name = name
        self.acro_form_params = {
            "name": name,
            "x": x,
            "y": y,
        }
        self.hook_params = []

        for each in self.USER_PARAMS:
            user_input, param = each
            if user_input in kwargs:
                value = kwargs[user_input]
                if user_input in self.COLOR_PARAMS:
                    value = field_color(value)
                self.acro_form_params[param] = value
            elif user_input in self.NONE_DEFAULTS:
                self.acro_form_params[param] = None

        for each in self.ALLOWED_HOOK_PARAMS:
            if each in kwargs:
                self.hook_params.append((each, kwargs.get(each)))

    def field_parameters(self) -> list[dict]:
        """Return one set of drawing parameters per annotation."""
        return [self.acro_form_params]

    @staticmethod
    def bulk_watermarks(widgets: List[Widget], stream: bytes) -> List[bytes]:
        """
        Generates watermarks for multiple widgets in bulk.

        This static method processes a list of widgets and a PDF stream to create
        a list of watermark streams, one for each page of the PDF. Widgets are
        grouped by their page number, and all widgets for a given page are drawn
        onto a single ReportLab canvas, which is then returned as the watermark
        stream for that page. This is more efficient than generating watermarks
        for each widget individually.

        Args:
            widgets (List[Widget]): A list of Widget objects to be watermarked.
            stream (bytes): The PDF stream to be watermarked.

        Returns:
            List[bytes]: A list of watermark streams (bytes), where the index
                         corresponds to the 0-based page index of the original PDF.
                         Each element is a byte stream representing the combined
                         watermark for that page. Pages without any widgets will
                         have an empty byte string (b"").
        """
        pdf = read_pdf(stream)
        page_count = len(pdf.pages)
        result = [b""] * page_count

        widgets_by_page = {}
        for widget in widgets:
            if widget.page_number not in widgets_by_page:
                widgets_by_page[widget.page_number] = []
            widgets_by_page[widget.page_number].append(widget)

        for page_num in range(1, page_count + 1):
            if page_num not in widgets_by_page:
                continue

            page = pdf.pages[page_num - 1]
            size = drawing_size(page)
            result[page_num - 1] = field_page(
                size,
                (
                    (widget.ACRO_FORM_FUNC, params)
                    for widget in widgets_by_page[page_num]
                    for params in widget.field_parameters()
                ),
            )

        return result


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
        required (Optional[bool]): Indicates whether the field is required to be
            filled by the user. Defaults to None, meaning not explicitly set.
        tooltip (Optional[str]): A tooltip message that appears when the user
            hovers over the field. Defaults to None.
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
    required: Optional[bool] = None
    tooltip: Optional[str] = None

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
