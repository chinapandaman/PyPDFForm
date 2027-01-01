"""
The internal names of the library that the CLI uses.

The other CLI modules import these names from here, and anything else from
the public `PyPDFForm` package. `make linting` fails an import from any other
CLI module into `PyPDFForm._lib`, so adding a name here is the only way to use
one more.
"""

from .._lib.backends.signing import is_nonpositive_serial_warning
from .._lib.core.constants import LINE_BREAK_ESCAPES, PdfVersion
from .._lib.core.errors import (
    ENABLE_DRAW_ON_PAGE,
    GENERATE_APPEARANCES,
    AppearancesNeededError,
    SignedPdfError,
    escape_key,
    quote_key,
)
from .._lib.core.rules.properties import is_finite_number, nullable
from .._lib.model.widgets.base import Widget
from .._lib.model.widgets.signature import is_signature_field
from .._lib.operations.inspect import count_widget_occurrences
from .._lib.operations.remove import get_field_keys
from .._lib.pdf.objects import get_page_count
from .._lib.wrapper.core import check_unsigned
from .._lib.wrapper.fill import check_fill
from .._lib.wrapper.rename import RENAME_ARGUMENT_RULES

__all__ = [
    "ENABLE_DRAW_ON_PAGE",
    "GENERATE_APPEARANCES",
    "LINE_BREAK_ESCAPES",
    "RENAME_ARGUMENT_RULES",
    "AppearancesNeededError",
    "PdfVersion",
    "SignedPdfError",
    "Widget",
    "check_fill",
    "check_unsigned",
    "count_widget_occurrences",
    "escape_key",
    "get_field_keys",
    "get_page_count",
    "is_finite_number",
    "is_nonpositive_serial_warning",
    "is_signature_field",
    "nullable",
    "quote_key",
]
