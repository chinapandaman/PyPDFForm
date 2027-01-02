"""
PyPDFForm provides Python APIs and CLI commands for working with PDF forms.

It helps users create, inspect, update, and fill PDF forms, plus handle common
PDF utilities such as extracting pages and merging documents.

The project supports PDF form features including:

- Text, checkbox, radio, dropdown, signature, and image fields.
- Field styling, sizing, positioning, visibility, and editability.
- Form data inspection and JSON schema generation.
- PDF annotations, raw drawing elements, metadata, scripts, and versions.

PyPDFForm aims to make PDF form automation straightforward whether it is used
from Python code or from the command line.
"""

__version__ = "8.0.0"

from ._lib.core.cache import CacheControl
from ._lib.core.errors import (
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PyPDFFormError,
    UnsupportedFeatureError,
)
from ._lib.model.annotations import Annotations
from ._lib.model.digital_signature import DigitalSignature
from ._lib.model.fields import Fields
from ._lib.model.raw import RawElements
from ._lib.model.widgets import Widgets
from ._lib.operations.blank import BlankPage
from ._lib.wrapper.pdf_wrapper import PdfArray, PdfWrapper

__all__ = [
    "PdfWrapper",
    "PdfArray",
    "CacheControl",
    "Annotations",
    "Fields",
    "BlankPage",
    "DigitalSignature",
    "RawElements",
    "Widgets",
    "PyPDFFormError",
    "InvalidInputError",
    "UnsupportedFeatureError",
    "InvalidOperationError",
    "OutputError",
]
