"""
Constants that several modules use.

A constant that only one module uses lives in that module, and PDF names, such
as `T` and `Kids`, are in `pdf_names`. These constants include the PDF versions
PyPDFForm supports, field flag bits, the widget property hooks that output and
styling handle specially, default fonts, the tokens and operators of default
appearances, the arguments every field needs, the bucket of copied fields
that aren't indexed by title, and the escapes of line breaks in messages.
"""

import re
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

# the tokens of a default appearance (/DA): PDF whitespace, a comment, a
# name, a run of other characters that aren't delimiters, such as a number or
# an operator, an array or dictionary bracket, a hexadecimal string, or the
# start of a literal string
TOKEN_PATTERN = re.compile(
    r"(?P<space>[\x00\t\n\x0c\r ]+)"
    r"|(?P<comment>%[^\r\n]*)"
    r"|(?P<name>/[^\x00\t\n\x0c\r ()<>\[\]{}/%]*)"
    r"|(?P<word>[^\x00\t\n\x0c\r ()<>\[\]{}/%]+)"
    r"|(?P<open>\[|<<)"
    r"|(?P<close>\]|>>)"
    r"|(?P<hex><[0-9A-Fa-f\x00\t\n\x0c\r ]*>)"
    r"|(?P<string>\()"
)
# a number in a default appearance, with ASCII digits only, since \d also
# matches the digits of other scripts
NUMBER_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
# the default appearance operators that set the font and size, and an RGB fill
# color
FONT_OPERATOR = "Tf"
RGB_OPERATOR = "rg"
# the gray, RGB, and CMYK fill color operators, and the operands each takes
COLOR_OPERAND_COUNTS = {"g": 1, RGB_OPERATOR: 3, "k": 4}
# every operator that changes the fill color, including through a color space
FILL_COLOR_OPERATORS = frozenset({"cs", "sc", "scn", *COLOR_OPERAND_COUNTS})

IMAGE_IMPORT_JAVASCRIPT = "event.target.buttonImportIcon();"

# the arguments that every field `bulk_create_fields` creates needs; field
# types make their others nullable
REQUIRED_FIELD_ARGUMENTS = frozenset({"name", "page_number", "x", "y"})

# the bucket of the copied fields whose /T `title_key` in
# `pdf/fields/copy_index.py` doesn't index
UNINDEXED = object()

# the characters str.splitlines() breaks lines at, written as escapes such as
# "\n", so that a field key or a message with one stays on one line
LINE_BREAK_ESCAPES = str.maketrans(
    {
        each: each.encode("unicode_escape").decode("ascii")
        for each in "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
    }
)
