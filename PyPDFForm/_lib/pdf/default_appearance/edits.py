"""
Change the font, font size, and font color that a default appearance (`/DA`)
sets, and rename the fonts it names.

A change rewrites only the operands it replaces and keeps the rest of the
string as it was, and writes numbers and names that the next change can read.
A string that can't be read, or that lacks the operation a change needs, is
rejected with an error rather than rewritten into an invalid one.
`rename_fonts` reads the string the relaxed way that `syntax` describes.
"""

import re
from collections.abc import Callable
from decimal import Decimal

from ...core.constants import (
    COLOR_OPERAND_COUNTS,
    FILL_COLOR_OPERATORS,
    FONT_OPERATOR,
    NUMBER_PATTERN,
    RGB_OPERATOR,
    TOKEN_PATTERN,
)
from ...core.errors import InvalidInputValueError, UnsupportedFeatureValueError
from .syntax import (
    Operation,
    decode,
    get_named_fonts,
    has_color_operands,
    has_font_and_size,
    parse,
)

# a # in a name that isn't followed by two hex digits, or that escapes NUL
_INVALID_NAME_ESCAPE = re.compile(r"#(?![0-9A-Fa-f]{2})|#00")


def _format_number(value: int | float) -> str:
    """
    Writes a number in the decimal form of a PDF number.

    A value whose text already has that form, such as `12` or `30.5`, is
    written as it is, and other numbers, such as `1e-05`, are written in that
    form, as `0.00001`. The text is that of the numeric value, not the
    value's own `str()`, so a subclass such as a float `Enum` is written as
    its number. Values are checked when they are assigned to the widget, so
    the number is finite.

    Args:
        value (int | float): The number, an `int` or `float` or a subclass.

    Returns:
        str: The number as PDF text.
    """
    text = int.__repr__(value) if isinstance(value, int) else float.__repr__(value)
    if not NUMBER_PATTERN.fullmatch(text):
        text = format(Decimal(text), "f")

    return text


def _get_font_operations(
    default_appearance: str, operations: list[Operation], change: str
) -> list[Operation]:
    """
    Gets the `Tf` operations of a default appearance string.

    Args:
        default_appearance (str): The `/DA` string, for errors.
        operations (list[Operation]): Its operations.
        change (str): What is being changed, such as `font size`, for errors.

    Returns:
        list[Operation]: Every `Tf` operation, each with a font and a size.

    Raises:
        ValueError: If there is no `Tf` operation, or one doesn't have a font
            followed by a numeric size.
    """
    result = [each for each in operations if each.operator == FONT_OPERATOR]
    if not result:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} has no "
            f"{FONT_OPERATOR} operator."
        )
        raise UnsupportedFeatureValueError(msg)

    for each in result:
        if not has_font_and_size(each):
            msg = (
                f"Cannot change the {change}: the {FONT_OPERATOR} operator of "
                f"/DA {default_appearance!r} needs a font and a font size."
            )
            raise UnsupportedFeatureValueError(msg)

    return result


def _replace(default_appearance: str, replacements: list[tuple]) -> str:
    """
    Replaces parts of a default appearance string.

    Args:
        default_appearance (str): The `/DA` string.
        replacements (list[tuple]): `(start, end, text)` tuples of parts
            that don't overlap.

    Returns:
        str: The string with each part replaced by its text.
    """
    result = default_appearance
    for start, end, text in sorted(replacements, reverse=True):
        result = result[:start] + text + result[end:]

    return result


def _rewrite(
    default_appearance: object,
    change: str,
    get_replacements: Callable[[str, list[Operation]], list[tuple]],
    relaxed: bool = False,
) -> str | bytes:
    """
    Replaces parts of a resolved `/DA` value, keeping its type.

    A byte string is read as `decode` describes, and the result is encoded
    the same way, so the bytes outside the replaced parts don't change.

    Args:
        default_appearance (object): The resolved `/DA` value.
        change (str): What is being changed, such as `font size`, for errors.
        get_replacements (Callable[[str, list[Operation]], list[tuple]]):
            Returns the `(start, end, text)` replacements for the `/DA` string
            and its operations.
        relaxed (bool): Whether to read the string the way the module
            docstring describes. What it skips stays as it is. Defaults to
            False.

    Returns:
        str | bytes: The changed `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If the value is not a string or can't be read.
    """
    text = decode(default_appearance)
    if text is None:
        msg = f"Cannot change the {change}: the field's /DA is not a string."
        # malformed PDF data, raised like every other /DA error
        raise UnsupportedFeatureValueError(msg)

    operations = parse(text, change, relaxed)
    result = _replace(text, get_replacements(text, operations))
    return result.encode("latin-1") if isinstance(default_appearance, bytes) else result


def _replace_font_operands(
    default_appearance: object,
    change: str,
    index: int,
    replacement: str,
) -> str | bytes:
    """
    Replaces an operand of every `Tf` operation of a default appearance.

    Args:
        default_appearance (object): The resolved `/DA` value.
        change (str): What is being changed, such as `font size`, for errors.
        index (int): The operand to replace: 0 for the font, 1 for the size.
        replacement (str): The operand's new text.

    Returns:
        str | bytes: The changed `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If the `/DA` can't be read, or has no `Tf` operation with a
            font and a numeric size.
    """
    return _rewrite(
        default_appearance,
        change,
        lambda text, operations: [
            (each.operands[index].start, each.operands[index].end, replacement)
            for each in _get_font_operations(text, operations, change)
        ],
    )


def _check_font_name(font: str) -> None:
    """
    Checks that a font name can be written in a default appearance.

    pypdf writes a `/DA` with characters outside its text encoding as UTF-16,
    so the name must be written in ASCII.

    Args:
        font (str): The font resource name, such as `/F1`.

    Raises:
        ValueError: If the font is not a single PDF name written in ASCII, such
            as one with a space or a character outside ASCII, which a name
            writes as an escape such as `#20`, or has a `#` that isn't followed
            by two hex digits, or `#00`.
    """
    match = TOKEN_PATTERN.fullmatch(font)
    if (
        match is None
        or match.lastgroup != "name"
        or not font.isascii()
        or _INVALID_NAME_ESCAPE.search(font)
    ):
        msg = (
            f"Cannot change the font: {font!r} is not a PDF name written in "
            "ASCII, with each # followed by two hex digits other than 00, such "
            "as #20 for a space."
        )
        raise InvalidInputValueError(msg)


def change_font(default_appearance: object, font: str) -> str | bytes:
    """
    Changes the font of every `Tf` operation of a default appearance.

    Args:
        default_appearance (object): The resolved `/DA` value.
        font (str): The font resource name, such as `/F1`.

    Returns:
        str | bytes: The changed `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If the font can't be written in a `/DA`, as
            `_check_font_name` describes, or the `/DA` can't be read or has no
            `Tf` operation with a font and a numeric size.
    """
    _check_font_name(font)
    return _replace_font_operands(default_appearance, "font", 0, font)


def rename_fonts(default_appearance: object, renamed: dict[str, str]) -> str | bytes:
    """
    Renames fonts in a default appearance.

    The string is read the way the module docstring describes. Each `Tf` with
    a font name and a size gets the new name of its font, if `renamed` has
    one. All of them change at once, so a new name isn't renamed again. The
    rest of the string stays as it is, including broken `Tf` operations.

    Args:
        default_appearance (object): The resolved `/DA` value.
        renamed (dict[str, str]): The new name of each font, by its name as
            `read_font_names` gives it. A new name is written as a PDF name,
            such as `/My#20Font`.

    Returns:
        str | bytes: The `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If a new name that it writes can't be written in a `/DA`,
            as `_check_font_name` describes, or the `/DA` can't be read.
    """

    def get_replacements(text: str, operations: list[Operation]) -> list[tuple]:
        result = [
            (font.start, font.end, renamed[name])
            for font, name in get_named_fonts(default_appearance, text, operations)
            if name in renamed
        ]
        # only the names it writes, so that the work grows with the fonts that
        # this /DA names rather than with every font that is renamed
        for each in dict.fromkeys(new_name for *_, new_name in result):
            _check_font_name(each)
        return result

    return _rewrite(default_appearance, "font", get_replacements, relaxed=True)


def change_font_size(default_appearance: object, font_size: float) -> str | bytes:
    """
    Changes the font size of every `Tf` operation of a default appearance.

    Args:
        default_appearance (object): The resolved `/DA` value.
        font_size (float): The font size, where 0 sizes the text to fit.

    Returns:
        str | bytes: The changed `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If the `/DA` can't be read or has no `Tf` operation with
            a font and a numeric size.
    """
    return _replace_font_operands(
        default_appearance, "font size", 1, _format_number(font_size)
    )


def _get_color_replacements(
    default_appearance: str, operations: list[Operation], color: str
) -> list[tuple]:
    """
    Gets the replacements that change the fill color of a default appearance.

    Args:
        default_appearance (str): The `/DA` string, for errors.
        operations (list[Operation]): Its operations.
        color (str): The `rg` operation that sets the new color.

    Returns:
        list[tuple]: The `(start, end, text)` replacements.

    Raises:
        ValueError: If a gray, RGB, or CMYK fill color operation doesn't have
            the number of numeric operands it takes.
    """
    replacements = []
    last = None
    for each in operations:
        if each.operator not in FILL_COLOR_OPERATORS:
            continue
        last = each
        count = COLOR_OPERAND_COUNTS.get(each.operator)
        if count is None:
            continue
        if not has_color_operands(each):
            msg = (
                f"Cannot change the font color: the {each.operator} operator of "
                f"/DA {default_appearance!r} needs {count} "
                f"{'number' if count == 1 else 'numbers'}."
            )
            raise UnsupportedFeatureValueError(msg)
        replacements.append((each.operands[0].start, each.end, color))

    # without a fill color operation, the color goes after the last operation
    if last is None and operations:
        last = operations[-1]
    if last is None:
        replacements.append((0, 0, color))
    elif last.operator not in COLOR_OPERAND_COUNTS:
        replacements.append((last.end, last.end, f" {color}"))

    return replacements


def change_font_color(default_appearance: object, font_color: tuple) -> str | bytes:
    """
    Changes the fill color of a default appearance to an RGB color.

    Every gray (`g`), RGB (`rg`), and CMYK (`k`) fill color operation is
    replaced by an `rg` operation with the new color. When the last operation
    that changes the fill color is not one of these, such as an `sc` or a `cs`
    that sets a color space, or there is none, an `rg` operation is added
    after it, or after the last operation, so the new color takes effect.
    Other operations, such as `Tf` and `Tz`, are kept.

    Args:
        default_appearance (object): The resolved `/DA` value.
        font_color (tuple): The RGB color, three numbers from 0 to 1, as the
            widget's `font_color` rule checks it.

    Returns:
        str | bytes: The changed `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If the `/DA` can't be read, or a gray, RGB, or CMYK fill
            color operation doesn't have the number of numeric operands it
            takes.
    """
    color = " ".join(_format_number(each) for each in font_color) + f" {RGB_OPERATOR}"

    return _rewrite(
        default_appearance,
        "font color",
        lambda text, operations: _get_color_replacements(text, operations, color),
    )
