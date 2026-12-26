"""
The base class of the builders that create fields for `bulk_create_fields`.

`Widget` maps a field's arguments to ReportLab's AcroForm parameters, keeps
the arguments that are applied after the field is created, and draws the
widgets of each page onto a page-aligned PDF, whose annotations are then
copied into the form.
"""

from __future__ import annotations

from ...backends.pypdf.adapter import read_pdf
from ...backends.pypdf.drawing import drawing_size
from ...backends.reportlab.drawing import field_color, field_page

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
        x: float | list[float],
        y: float | list[float],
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
            x (float | list[float]): X coordinate(s) of the widget. Can be a single float or a
                list of floats.
            y (float | list[float]): Y coordinate(s) of the widget. Can be a single float or a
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
    def bulk_watermarks(widgets: list[Widget], stream: bytes) -> list[bytes]:
        """
        Generates watermarks for multiple widgets in bulk.

        This static method processes a list of widgets and a PDF stream to create
        a list of watermark streams, one for each page of the PDF. Widgets are
        grouped by their page number, and all widgets for a given page are drawn
        onto a single ReportLab canvas, which is then returned as the watermark
        stream for that page. This is more efficient than generating watermarks
        for each widget individually.

        Args:
            widgets (list[Widget]): A list of Widget objects to be watermarked.
            stream (bytes): The PDF stream to be watermarked.

        Returns:
            list[bytes]: A list of watermark streams (bytes), where the index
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
