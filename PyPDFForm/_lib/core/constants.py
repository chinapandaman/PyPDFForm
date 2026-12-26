"""
Constants that several modules use.

A constant that only one module uses lives in that module, and PDF names, such
as `T` and `Kids`, are in `pdf_names`. These constants include the PDF versions
PyPDFForm supports, field flag bits, the widget property hooks that output and
styling handle specially, and default fonts.
"""

from enum import Enum
from typing import Literal

from .pdf_names import (
    ColorSpace,
    ExtGState,
    Fields,
    Font,
    Hide,
    MacRomanEncoding,
    Pattern,
    Properties,
    ResetForm,
    Shading,
    SubmitForm,
    T,
    WinAnsiEncoding,
    XObject,
)


class PdfVersion(str, Enum):
    """PDF versions supported by PyPDFForm."""

    # Keep the existing enum member names.
    # pylint: disable=invalid-name
    pdf_1_0 = "1.0"
    pdf_1_1 = "1.1"
    pdf_1_2 = "1.2"
    pdf_1_3 = "1.3"
    pdf_1_4 = "1.4"
    pdf_1_5 = "1.5"
    pdf_1_6 = "1.6"
    pdf_1_7 = "1.7"
    pdf_2_0 = "2.0"


PDF_VERSIONS = tuple(version.value for version in PdfVersion)

# the Python codec of each simple font encoding that generated appearances
# are read and drawn in
ENCODING_CODECS = {WinAnsiEncoding: "cp1252", MacRomanEncoding: "mac_roman"}

FONT_NAME_PREFIX = "/F"

# the prefix of the new name of each kind of resource whose name isn't UTF-8
RESOURCE_NAME_PREFIXES = {
    Font: FONT_NAME_PREFIX,
    XObject: "/X",
    ExtGState: "/GS",
    ColorSpace: "/CS",
    Pattern: "/P",
    Shading: "/Sh",
    Properties: "/MC",
}

# action type -> the entry that names the fields or annotations it acts on
NAMED_TARGETS = {ResetForm: Fields, SubmitForm: Fields, Hide: T}

# Field flag bits
READ_ONLY = 1 << 0
REQUIRED = 1 << 1
MULTILINE = 1 << 12
PASSWORD = 1 << 13
PUSHBUTTON = 1 << 16
COMB = 1 << 24

# annotation flag bits
HIDDEN = 1 << 1

# widget property hooks that write a JavaScript action, whatever the script
ScriptHook = Literal[
    "update_field_on_hovered_over_javascript",
    "update_field_on_hovered_off_javascript",
    "update_field_on_mouse_pressed_javascript",
    "update_field_on_mouse_released_javascript",
    "update_field_on_focused_javascript",
    "update_field_on_blurred_javascript",
]
# the font hook, whose user-facing font names PdfWrapper maps to resource names
FONT_HOOK = "update_text_field_font"
# the dropdown choices hook; trigger_widget_hooks moves each field's selection
# after it, and PdfWrapper reads the selection back
CHOICES_HOOK = "update_dropdown_choices"
# widget property hooks that change the default appearance (/DA), which a
# field can inherit from its ancestors or the AcroForm; they get the AcroForm
DEFAULT_APPEARANCE_HOOKS = frozenset(
    {
        FONT_HOOK,
        "update_text_field_font_size",
        "update_text_field_font_color",
    }
)

DEFAULT_FONT = "Helvetica"
DEFAULT_FONT_SIZE = 12
DEFAULT_FONT_COLOR = (0, 0, 0)

IMAGE_IMPORT_JAVASCRIPT = "event.target.buttonImportIcon();"
