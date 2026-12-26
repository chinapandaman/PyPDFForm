"""
Read the font, font size, and colors that a default appearance (`/DA`) sets,
and the fonts it names.

A string that can't be read gives no value. `read_font_names` reads the string
the relaxed way that `syntax` describes.
"""

from fractions import Fraction
from typing import NamedTuple

from ...core.constants import COLOR_OPERAND_COUNTS, FILL_COLOR_OPERATORS, FONT_OPERATOR
from ...core.pdf_names import ColorSpace, Pattern
from .syntax import (
    Operation,
    get_name,
    get_named_fonts,
    has_color_operands,
    has_font_and_size,
    read_operations,
)

_COLOR_OPERATORS = FILL_COLOR_OPERATORS | {"CS", "SC", "SCN", "G", "RG", "K"}
# the color operators that set the fill color space, as well as the color
_FILL_SPACE_OPERATORS = frozenset({"cs", *COLOR_OPERAND_COUNTS})
# the category of the resource that a color operator's name operand names; `cs`
# and `CS` can also name a color space family, which isn't a resource
_COLOR_RESOURCES = {
    "cs": ColorSpace,
    "CS": ColorSpace,
    "scn": Pattern,
    "SCN": Pattern,
}
_COLOR_SPACE_FAMILIES = frozenset(
    {"/DeviceGray", "/DeviceRGB", "/DeviceCMYK", "/Pattern"}
)


class TextStyle(NamedTuple):
    """
    The font, font size, and font color that a default appearance sets.

    Attributes:
        font (str | None): The font resource name, as the `/DA` writes it,
            such as `/Helv` or `/My#20Font`.
        font_size (float | None): The font size, where 0 sizes the text to
            fit.
        font_color (tuple | None): The fill color, as an RGB tuple.
    """

    font: str | None
    font_size: float | None
    font_color: tuple | None


def read_default_appearance(default_appearance: object) -> TextStyle:
    """
    Reads the font, font size, and font color of a default appearance.

    The last `Tf` operation sets the font and font size, and the last
    operation that changes the fill color sets the color, as for the text a
    viewer draws. A gray (`g`) or CMYK (`k`) color is converted to RGB as
    ISO 32000-1 specifies: a gray level `v` is `(v, v, v)`, and a CMYK color
    `(c, m, y, k)` is `(1 - min(1, c + k), 1 - min(1, m + k), 1 - min(1, y + k))`.
    Each is None when the `/DA` doesn't set it, or sets it in a way that can't
    be read, such as a `Tf` without a numeric size, or a color set through a
    color space with `sc`. A value that isn't a string, or a string that can't
    be read, such as one with `{`, sets none of them. A whole number reads as
    an int, such as `12` or `12.0`, and any other number as a float.

    Viewers such as Poppler can still use the font of a string that can't be
    read here. `read_font_names` reads it.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.

    Returns:
        TextStyle: The font, font size, and font color, each None when the
            `/DA` doesn't set it.
    """
    font = font_size = font_color = None
    text, operations = read_operations(default_appearance)

    fonts = [each for each in operations if each.operator == FONT_OPERATOR]
    if fonts and has_font_and_size(fonts[-1]):
        name, size = fonts[-1].operands
        font = text[name.start : name.end]
        font_size = _read_number(text[size.start : size.end])

    colors = [each for each in operations if each.operator in FILL_COLOR_OPERATORS]
    if (
        colors
        and colors[-1].operator in COLOR_OPERAND_COUNTS
        and has_color_operands(colors[-1])
    ):
        font_color = _read_rgb_color(text, colors[-1])

    return TextStyle(font, font_size, font_color)


class TextColors(NamedTuple):
    """
    The color operations of a default appearance.

    Attributes:
        operations (list[str]): The color operations, as the `/DA` writes
            them.
        resources (list[tuple[str, str]]): The resources they name, each as
            its category, `/ColorSpace` or `/Pattern`, and its name, as
            `get_name` gives it. A device color space, such as `/DeviceRGB`,
            isn't a resource.
    """

    operations: list[str]
    resources: list[tuple[str, str]]


class DrawingStyle(NamedTuple):
    """
    The font, font size, and colors that a default appearance draws text with.

    Attributes:
        font (str): The font resource name, as `get_name` gives it, such as
            `/F1` for `/F#31`.
        font_operand (str): The font operand, as the `/DA` writes it.
        font_size (float): The font size, where 0 sizes the text to fit.
        colors (TextColors): The color operations and the resources they name.
    """

    font: str
    font_operand: str
    font_size: float
    colors: TextColors


def read_drawing_style(default_appearance: object) -> DrawingStyle | None:
    """
    Reads how a default appearance draws text, for drawing the text with it.

    The last `Tf` operation sets the font and font size, as for
    `read_default_appearance`. The color operations are kept as they are
    written, including a color set through a color space, with the color
    spaces and patterns they name.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.

    Returns:
        DrawingStyle | None: The font, font size, and color operations, or
            None when the value isn't a string or can't be read, has no `Tf`
            with a font name and a numeric size, or has another operation,
            such as character spacing (`Tc`), which changes how wide the
            text is.
    """
    text, operations = read_operations(default_appearance)
    fonts = [each for each in operations if each.operator == FONT_OPERATOR]
    if (
        not fonts
        or not has_font_and_size(fonts[-1])
        or fonts[-1].operands[0].kind != "name"
        or any(
            each.operator not in _COLOR_OPERATORS | {FONT_OPERATOR}
            for each in operations
        )
    ):
        return None

    name, size = fonts[-1].operands
    font = text[name.start : name.end]
    return DrawingStyle(
        get_name(default_appearance, font),
        font,
        _read_number(text[size.start : size.end]),
        _get_colors(default_appearance, text, operations),
    )


def read_text_colors(default_appearance: object) -> TextColors:
    """
    Reads the color operations of a default appearance, whatever else it sets.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.

    Returns:
        TextColors: The color operations, with the color spaces and patterns
            they name, both empty when the value isn't a string or can't be
            read.
    """
    text, operations = read_operations(default_appearance)
    return _get_colors(default_appearance, text, operations)


def sets_fill_color_space(colors: list[str]) -> bool:
    """
    Tells whether color operations set the fill color space.

    An operation that sets it also sets the fill color, so text drawn after
    them doesn't keep the fill color that earlier operations set. `sc` and
    `scn` alone set a color in the current fill color space.

    Args:
        colors (list[str]): The color operations, as `TextColors` gives them.

    Returns:
        bool: True when one of them is `g`, `rg`, `k` or `cs`.
    """
    return any(each.split()[-1] in _FILL_SPACE_OPERATORS for each in colors)


def _get_colors(
    default_appearance: object, text: str, operations: list[Operation]
) -> TextColors:
    """
    Gets the color operations of a default appearance and what they name.

    Args:
        default_appearance (object): The resolved `/DA` value, for the names.
        text (str): The value, as `decode` gives it.
        operations (list[Operation]): Its operations.

    Returns:
        TextColors: The color operations, as written, and their resources.
    """
    colors = [
        text[
            (
                each.operands[0].start
                if each.operands
                else each.end - len(each.operator)
            ) : each.end
        ]
        for each in operations
        if each.operator in _COLOR_OPERATORS
    ]
    return TextColors(
        colors, _get_color_resources(default_appearance, text, operations)
    )


def _get_color_resources(
    default_appearance: object, text: str, operations: list[Operation]
) -> list[tuple[str, str]]:
    """
    Gets the color spaces and patterns that a default appearance names.

    Args:
        default_appearance (object): The resolved `/DA` value, for the names.
        text (str): The value, as `decode` gives it.
        operations (list[Operation]): Its operations.

    Returns:
        list[tuple[str, str]]: Each resource's category and name, as
            `TextColors` describes, in order.
    """
    resources = []
    for each in operations:
        category = _COLOR_RESOURCES.get(each.operator)
        for operand in each.operands:
            if category is None or operand.kind != "name":
                continue
            name = get_name(default_appearance, text[operand.start : operand.end])
            if category == Pattern or name not in _COLOR_SPACE_FAMILIES:
                resources.append((category, name))
    return resources


def read_font_names(default_appearance: object) -> list[str]:
    """
    Reads the names of the fonts that a default appearance names.

    The string is read the way the module docstring describes. So
    `/F1 12 Tf {0} 0 g` names `/F1`, although `read_default_appearance` reads
    no font from it.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.

    Returns:
        list[str]: The name of the font of each `Tf` with a font name and a
            size, in order and without repeats, as `get_name` gives it, such
            as `/F1` for `/F#31`. It is empty when there is none, or the value
            can't be read.
    """
    text, operations = read_operations(default_appearance, relaxed=True)
    fonts = get_named_fonts(default_appearance, text, operations)
    return list(dict.fromkeys(name for _, name in fonts))


def _read_rgb_color(default_appearance: str, operation: Operation) -> tuple:
    """
    Reads a gray, RGB, or CMYK fill color operation as an RGB color.

    The components are computed as exact fractions, so the result doesn't
    depend on the caller's decimal context.

    Args:
        default_appearance (str): The `/DA` string.
        operation (Operation): A `g`, `rg`, or `k` operation with its
            numeric operands.

    Returns:
        tuple: The red, green, and blue components.
    """
    values = [
        Fraction(default_appearance[each.start : each.end])
        for each in operation.operands
    ]
    if operation.operator == "g":
        values *= 3
    elif operation.operator == "k":
        black = values[3]
        values = [1 - min(Fraction(1), each + black) for each in values[:3]]

    return tuple(_to_number(each) for each in values)


def _read_number(text: str) -> float:
    """
    Reads the text of a PDF number.

    Args:
        text (str): The number's text, such as `12` or `.5`.

    Returns:
        float: The number, as an int when it is whole.
    """
    return _to_number(Fraction(text))


def _to_number(value: Fraction) -> float:
    """
    Converts an exact number to an int when it is whole, or to a float.

    Args:
        value (Fraction): The number.

    Returns:
        float: The number, as an int when it is whole.
    """
    return int(value) if value.denominator == 1 else float(value)
