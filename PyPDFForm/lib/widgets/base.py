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
from functools import lru_cache
from inspect import signature
from io import BytesIO
from typing import List, Optional

from pypdf import PageObject, PdfReader
from reportlab.lib.colors import Color
from reportlab.pdfgen.canvas import Canvas

from ..constants import fieldFlags, required
from ..middleware.base import Widget as MiddlewareWidget
from ..middleware.rules import Arguments, FieldName, Integer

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
            x (float | List[float]): X coordinate(s) of the widget. Can be a single float or a list of floats.
            y (float | List[float]): Y coordinate(s) of the widget. Can be a single float or a list of floats.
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
                    value = Color(
                        value[0],
                        value[1],
                        value[2],
                        value[3] if len(value) == 4 else 1,
                    )
                self.acro_form_params[param] = value
            elif user_input in self.NONE_DEFAULTS:
                self.acro_form_params[param] = None

        for each in self.ALLOWED_HOOK_PARAMS:
            if each in kwargs:
                self.hook_params.append((each, kwargs.get(each)))

    @staticmethod
    @lru_cache(maxsize=8)
    def _get_default_field_flags(acro_form_class: type, acro_form_func: str) -> tuple:
        """
        Retrieves the default field flags for a ReportLab AcroForm method.

        Args:
            acro_form_class (type): The ReportLab AcroForm class.
            acro_form_func (str): The AcroForm method name.

        Returns:
            tuple: The default field flags split into individual flag names.
        """
        default_flags = signature(
            getattr(acro_form_class, acro_form_func)
        ).parameters.get(fieldFlags)
        return (
            tuple(default_flags.default.split(" "))
            if default_flags and default_flags.default
            else ()
        )

    def _required_handler(self, canvas: Canvas) -> None:
        """
        Handles the 'Required' flag for the widget's AcroForm field.

        This method inspects the default flags of the AcroForm function associated
        with the widget and modifies them based on the widget's 'required' parameter.
        If the widget is marked as required, the 'required' flag is added to the
        AcroForm field flags; otherwise, it is removed. This ensures the PDF form
        field's required status is correctly reflected.

        Args:
            canvas (Canvas): The ReportLab canvas object used for PDF operations.
        """
        default_flags = list(
            self._get_default_field_flags(type(canvas.acroForm), self.ACRO_FORM_FUNC)
        )

        if self.acro_form_params.get(required):
            default_flags.append(required)
        else:
            if required in default_flags:
                default_flags.remove(required)

        default_flags = " ".join(list(set(default_flags)))
        self.acro_form_params[fieldFlags] = default_flags
        if required in self.acro_form_params:
            del self.acro_form_params[required]

    def canvas_operations(self, canvas: Canvas) -> None:
        """
        Performs canvas operations for the widget.

        This method uses the ReportLab library to draw the widget on the PDF canvas.
        It retrieves the configured AcroForm function from the canvas and calls it
        with the widget's prepared ReportLab parameters.

        Args:
            canvas (Canvas): Canvas object to operate on.

        Returns:
            None
        """
        getattr(canvas.acroForm, self.ACRO_FORM_FUNC)(**self.acro_form_params)

    @staticmethod
    def create_watermark_canvas(page: PageObject) -> tuple[BytesIO, Canvas]:
        """
        Creates a PDF canvas sized to a source page.

        Args:
            page (PageObject): The source PDF page whose media box defines the
                canvas size.

        Returns:
            tuple[BytesIO, Canvas]: The in-memory stream and its PDF canvas.
        """
        watermark = BytesIO()
        canvas = Canvas(
            watermark,
            pagesize=(
                float(page.mediabox[2]),
                float(page.mediabox[3]),
            ),
        )
        return watermark, canvas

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
        pdf = PdfReader(BytesIO(stream))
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
            # Use a fresh buffer per page to avoid stale trailing bytes
            # when the current page watermark is smaller than a previous page.
            watermark, canvas = Widget.create_watermark_canvas(page)

            for widget in widgets_by_page[page_num]:
                getattr(widget, "_required_handler")(canvas)
                widget.canvas_operations(canvas)

            canvas.showPage()
            canvas.save()
            watermark.seek(0)
            result[page_num - 1] = watermark.read()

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
