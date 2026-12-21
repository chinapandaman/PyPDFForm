# -*- coding: utf-8 -*-
# pylint: disable=invalid-name  # Public package name.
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

__version__ = "7.2.0"

from .lib.annotations import Annotations
from .lib.assets.blank import BlankPage
from .lib.cache import CacheControl
from .lib.errors import (
    InvalidInputError,
    InvalidOperationError,
    OutputError,
    PyPDFFormError,
    UnsupportedFeatureError,
)
from .lib.middleware import Widgets
from .lib.raw import RawElements
from .lib.widgets import Fields
from .lib.wrapper import PdfArray, PdfWrapper

__all__ = [
    "PdfWrapper",
    "PdfArray",
    "CacheControl",
    "Annotations",
    "Fields",
    "BlankPage",
    "RawElements",
    "Widgets",
    "PyPDFFormError",
    "InvalidInputError",
    "UnsupportedFeatureError",
    "InvalidOperationError",
    "OutputError",
]
