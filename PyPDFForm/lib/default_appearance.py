# -*- coding: utf-8 -*-
"""
Module for reading and changing the default appearance (`/DA`) of variable
text fields.

A default appearance is a sequence of PDF content stream operations, such as
`/Helv 12 Tf 0 g`, that sets the font, font size, and color of a field's text.
It is read as tokens rather than split on spaces, so line breaks, repeated
spaces, comments, array operands such as a dash pattern, and operations in any
order are understood. A change rewrites only the operands it replaces and keeps
the rest of the string as it was, and writes numbers and names that the next
change can read. A string that can't be read, or that lacks the operation a
change needs, is rejected with an error rather than rewritten into an invalid
one; reading such a string gives no value instead.

Viewers such as Poppler are less strict. `read_font_names` reads the fonts
that a string names, and `rename_fonts` renames them. Both read the string
this way, which is called relaxed:

- A character that can't start a token is skipped, such as `{`.
- A closing bracket with nothing to close is skipped.
- Extra operands at the end are skipped.
- A `<` starts a string up to the next `>`, even if what's inside isn't hex.
- A `Tf` uses the two operands just before it. The size can be anything.
- Every `Tf` with a font name and a size counts. Viewers use the one in effect
  at the end, which a `Q` can bring back from before its `q`. The `font`
  property reads the last one. Renaming them all keeps both on their fonts.

Style changes and `read_default_appearance` don't read this way.
"""

import re
from collections.abc import Callable, Iterator
from contextlib import suppress
from decimal import Decimal
from fractions import Fraction
from typing import Dict, List, NamedTuple, Optional, Tuple

from pypdf.generic import NameObject, encode_pdfdocencoding

from .constants import ColorSpace, Pattern
from .errors import InvalidInputValueError, UnsupportedFeatureValueError

# PDF whitespace, a comment, a name, a run of other characters that aren't
# delimiters, such as a number or an operator, an array or dictionary
# bracket, a hexadecimal string, or the start of a literal string
_TOKEN_PATTERN = re.compile(
    r"(?P<space>[\x00\t\n\x0c\r ]+)"
    r"|(?P<comment>%[^\r\n]*)"
    r"|(?P<name>/[^\x00\t\n\x0c\r ()<>\[\]{}/%]*)"
    r"|(?P<word>[^\x00\t\n\x0c\r ()<>\[\]{}/%]+)"
    r"|(?P<open>\[|<<)"
    r"|(?P<close>\]|>>)"
    r"|(?P<hex><[0-9A-Fa-f\x00\t\n\x0c\r ]*>)"
    r"|(?P<string>\()"
)
# a hexadecimal string with characters that aren't hex digits, which viewers
# such as Poppler still read as one string, up to the next >
_RELAXED_HEX_PATTERN = re.compile(r"(?P<hex><[^>]*>)")
# the closing bracket of each array or dictionary bracket, and the kind of
# the operand it encloses
_CONTAINERS = {"[": ("]", "array"), "<<": (">>", "dictionary")}
# ASCII digits only, since \d also matches the digits of other scripts
_NUMBER_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
# a # in a name that isn't followed by two hex digits, or that escapes NUL
_INVALID_NAME_ESCAPE = re.compile(r"#(?![0-9A-Fa-f]{2})|#00")
# the content stream operators of ISO 32000; any other word is an operand,
# such as a font name written without its slash
_OPERATORS = frozenset(
    {
        *("b", "B", "b*", "B*", "BDC", "BI", "BMC", "BT", "BX", "c", "cm", "CS"),
        *("cs", "d", "d0", "d1", "Do", "DP", "EI", "EMC", "ET", "EX", "f", "F"),
        *("f*", "G", "g", "gs", "h", "i", "ID", "j", "J", "K", "k", "l", "m"),
        *("M", "MP", "n", "q", "Q", "re", "RG", "rg", "ri", "s", "S", "SC", "sc"),
        *("SCN", "scn", "sh", "T*", "Tc", "Td", "TD", "Tf", "Tj", "TJ", "TL"),
        *("Tm", "Tr", "Ts", "Tw", "Tz", "v", "w", "W", "W*", "y", "'", '"'),
    }
)
_FONT_OPERATOR = "Tf"
_RGB_OPERATOR = "rg"
# the gray, RGB, and CMYK fill color operators, and the operands each takes
_COLOR_OPERAND_COUNTS = {"g": 1, _RGB_OPERATOR: 3, "k": 4}
# every operator that changes the fill color, including through a color space
_FILL_COLOR_OPERATORS = frozenset({"cs", "sc", "scn", *_COLOR_OPERAND_COUNTS})
_COLOR_OPERATORS = _FILL_COLOR_OPERATORS | {"CS", "SC", "SCN", "G", "RG", "K"}
# the color operators that set the fill color space, as well as the color
_FILL_SPACE_OPERATORS = frozenset({"cs", *_COLOR_OPERAND_COUNTS})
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


class _Token(NamedTuple):
    """
    A token of a default appearance string.

    Attributes:
        kind (str): `operator`, or the kind of an operand: `name`, `number`,
            `string` for a literal or hexadecimal string, `array` for a whole
            array or `dictionary` for a whole dictionary, including anything
            in it, or `word` for any other operand, such as a font name
            written without its slash.
        start (int): The index of its first character.
        end (int): The index after its last character.
    """

    kind: str
    start: int
    end: int


class _Operation(NamedTuple):
    """
    An operator and the operands before it.

    Attributes:
        operator (str): The operator, such as `Tf`.
        end (int): The index after the operator.
        operands (List[_Token]): Its operands, in order.
    """

    operator: str
    end: int
    operands: List[_Token]


def _tokenize(
    default_appearance: str, change: str, relaxed: bool = False
) -> Iterator[_Token]:
    """
    Reads the tokens of a default appearance string.

    Whitespace and comments are skipped. A literal or hexadecimal string is
    one token, and so is an array or a dictionary, with anything in it.

    Args:
        default_appearance (str): The `/DA` string.
        change (str): What is being changed, such as `font size`, for errors.
        relaxed (bool): Whether to read the string the way the module
            docstring describes, instead of raising. Defaults to False.

    Yields:
        _Token: Each operator and operand, in order.

    Raises:
        ValueError: If the string has an unclosed string, array, or
            dictionary. Unless `relaxed` is True, also if it has a character
            that can't start a token, or a bracket that doesn't close the
            innermost open array or dictionary.
    """
    # the bracket that opened each array or dictionary, and where it starts
    containers: List[tuple[str, int]] = []
    position = 0
    while position < len(default_appearance):
        match = _TOKEN_PATTERN.match(default_appearance, position)
        if match is None and relaxed:
            match = _match_bad_hex(default_appearance, position, change)
        if match is None or _closes_other(match, containers):
            position += _skip_unexpected(
                default_appearance, position, match, change, relaxed
            )
            continue

        start = match.start()
        position = (
            _skip_literal_string(default_appearance, position, change)
            if match.lastgroup == "string"
            else match.end()
        )
        token = _read_token(match, start, position, containers)
        if token is not None:
            yield token

    if containers:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} has an "
            f"unclosed {containers[-1][0]!r}."
        )
        raise UnsupportedFeatureValueError(msg)


def _closes_other(match: re.Match[str], containers: List[tuple[str, int]]) -> bool:
    """
    Checks whether a token is a bracket that doesn't close the innermost container.

    Args:
        match (re.Match[str]): The token.
        containers (List[tuple[str, int]]): The open arrays and dictionaries,
            innermost last, each with the bracket that opened it and its
            index.

    Returns:
        bool: True for a closing bracket without an open container, or of
            another kind than the innermost one.
    """
    return match.lastgroup == "close" and (
        not containers or _CONTAINERS[containers[-1][0]][0] != match.group()
    )


def _skip_unexpected(
    default_appearance: str,
    position: int,
    match: Optional[re.Match[str]],
    change: str,
    relaxed: bool,
) -> int:
    """
    Skips a character or token that can't come where it is.

    Args:
        default_appearance (str): The `/DA` string.
        position (int): The index where it starts.
        match (Optional[re.Match[str]]): The token, or None for a character
            that can't start one.
        change (str): What is being changed, such as `font size`, for errors.
        relaxed (bool): Whether to skip it instead of raising.

    Returns:
        int: The number of characters to skip, the whole token or else one.

    Raises:
        ValueError: Unless `relaxed` is True.
    """
    if not relaxed:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} has an "
            f"unexpected {default_appearance[position]!r}."
        )
        raise UnsupportedFeatureValueError(msg)
    return 1 if match is None else len(match.group())


def _read_token(
    match: re.Match[str], start: int, end: int, containers: List[tuple[str, int]]
) -> Optional[_Token]:
    """
    Reads a token outside any container, and follows arrays and dictionaries.

    Args:
        match (re.Match[str]): The token, which can come where it is.
        start (int): The index of its first character.
        end (int): The index after its last character.
        containers (List[tuple[str, int]]): The open arrays and dictionaries,
            changed in place when the token opens or closes one.

    Returns:
        Optional[_Token]: The operator or operand, a whole array or
            dictionary when the token closes the outermost one, or None for
            whitespace, a comment, or a token inside a container.
    """
    if match.lastgroup == "open":
        containers.append((match.group(), start))
    elif match.lastgroup == "close":
        bracket, opened = containers.pop()
        if not containers:
            return _Token(_CONTAINERS[bracket][1], opened, end)
    elif not containers and match.lastgroup in ("hex", "string"):
        return _Token("string", start, end)
    elif not containers and match.lastgroup == "name":
        return _Token("name", start, end)
    elif not containers and match.lastgroup == "word":
        return _Token(_get_word_kind(match.group()), start, end)
    return None


def _match_bad_hex(
    default_appearance: str, position: int, change: str
) -> Optional[re.Match[str]]:
    """
    Matches a hexadecimal string with characters that aren't hex digits.

    It is a `<` that doesn't start a dictionary or a valid hexadecimal string.
    Viewers such as Poppler still read it as a string up to the next `>`, so
    what is inside isn't read as operations.

    Args:
        default_appearance (str): The `/DA` string.
        position (int): The index where no other token starts.
        change (str): What is being changed, such as `font size`, for errors.

    Returns:
        Optional[re.Match[str]]: The string, or None when the position has no
            `<`.

    Raises:
        ValueError: If the `<` has no `>` after it, which is an unclosed
            string.
    """
    if default_appearance[position] != "<":
        return None

    match = _RELAXED_HEX_PATTERN.match(default_appearance, position)
    if match is None:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} has an "
            "unclosed '<'."
        )
        raise UnsupportedFeatureValueError(msg)

    return match


def _skip_literal_string(default_appearance: str, position: int, change: str) -> int:
    """
    Finds the end of a literal string, such as `(a \\) (b) c)`.

    Parentheses in it are balanced unless escaped with a backslash, which
    also escapes a backslash, as ISO 32000-1 specifies.

    Args:
        default_appearance (str): The `/DA` string.
        position (int): The index of the string's opening parenthesis.
        change (str): What is being changed, such as `font size`, for errors.

    Returns:
        int: The index after its closing parenthesis.

    Raises:
        ValueError: If the string isn't closed.
    """
    depth = 0
    while position < len(default_appearance):
        character = default_appearance[position]
        if character == "\\":
            position += 1
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if not depth:
                return position + 1
        position += 1

    msg = f"Cannot change the {change}: /DA {default_appearance!r} has an unclosed '('."
    raise UnsupportedFeatureValueError(msg)


def _get_word_kind(text: str) -> str:
    """
    Gets the kind of a token that is neither a name nor an array.

    Args:
        text (str): The token's text.

    Returns:
        str: `number`, `operator`, or `word` for any other operand.
    """
    if _NUMBER_PATTERN.fullmatch(text):
        return "number"

    return "operator" if text in _OPERATORS else "word"


def _parse(
    default_appearance: str, change: str, relaxed: bool = False
) -> List[_Operation]:
    """
    Reads the operations of a default appearance string.

    Args:
        default_appearance (str): The `/DA` string.
        change (str): What is being changed, such as `font size`, for errors.
        relaxed (bool): Whether to read the string the way the module
            docstring describes, instead of raising. Defaults to False.

    Returns:
        List[_Operation]: The operations, in order.

    Raises:
        ValueError: If the string can't be read as tokens. Unless `relaxed` is
            True, also if it ends with operands that no operator uses.
    """
    operations = []
    operands = []
    for token in _tokenize(default_appearance, change, relaxed):
        if token.kind == "operator":
            operator = default_appearance[token.start : token.end]
            # viewers use the font and size just before a Tf
            if relaxed and operator == _FONT_OPERATOR:
                operands = operands[-2:]
            operations.append(_Operation(operator, token.end, operands))
            operands = []
        else:
            operands.append(token)

    if operands and not relaxed:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} ends with "
            "operands that no operator uses."
        )
        raise UnsupportedFeatureValueError(msg)

    return operations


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
    if not _NUMBER_PATTERN.fullmatch(text):
        text = format(Decimal(text), "f")

    return text


def _has_font_and_size(operation: _Operation) -> bool:
    """
    Checks whether a `Tf` operation has a font followed by a numeric size.

    Args:
        operation (_Operation): The `Tf` operation.

    Returns:
        bool: True if its operands are a font, with or without its slash, and
            a number.
    """
    return (
        len(operation.operands) == 2
        and operation.operands[0].kind in ("name", "word")
        and operation.operands[1].kind == "number"
    )


def _has_color_operands(operation: _Operation) -> bool:
    """
    Checks whether a gray, RGB, or CMYK fill color operation has its operands.

    Args:
        operation (_Operation): A `g`, `rg`, or `k` operation.

    Returns:
        bool: True if it has the number of numeric operands it takes.
    """
    return len(operation.operands) == _COLOR_OPERAND_COUNTS[operation.operator] and all(
        operand.kind == "number" for operand in operation.operands
    )


def _get_font_operations(
    default_appearance: str, operations: List[_Operation], change: str
) -> List[_Operation]:
    """
    Gets the `Tf` operations of a default appearance string.

    Args:
        default_appearance (str): The `/DA` string, for errors.
        operations (List[_Operation]): Its operations.
        change (str): What is being changed, such as `font size`, for errors.

    Returns:
        List[_Operation]: Every `Tf` operation, each with a font and a size.

    Raises:
        ValueError: If there is no `Tf` operation, or one doesn't have a font
            followed by a numeric size.
    """
    result = [each for each in operations if each.operator == _FONT_OPERATOR]
    if not result:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} has no "
            f"{_FONT_OPERATOR} operator."
        )
        raise UnsupportedFeatureValueError(msg)

    for each in result:
        if not _has_font_and_size(each):
            msg = (
                f"Cannot change the {change}: the {_FONT_OPERATOR} operator of "
                f"/DA {default_appearance!r} needs a font and a font size."
            )
            raise UnsupportedFeatureValueError(msg)

    return result


def _replace(default_appearance: str, replacements: List[tuple]) -> str:
    """
    Replaces parts of a default appearance string.

    Args:
        default_appearance (str): The `/DA` string.
        replacements (List[tuple]): `(start, end, text)` tuples of parts
            that don't overlap.

    Returns:
        str: The string with each part replaced by its text.
    """
    result = default_appearance
    for start, end, text in sorted(replacements, reverse=True):
        result = result[:start] + text + result[end:]

    return result


def _decode(default_appearance: object) -> str | None:
    """
    Reads a resolved `/DA` value as a string.

    A string that pypdf can't decode as text, such as one with a NUL
    character, which is PDF whitespace, is a byte string. Its bytes are read as
    Latin-1, which maps each byte to the character with the same code. A PDF
    name isn't a string, although pypdf reads it as a `str`.

    Args:
        default_appearance (object): The resolved `/DA` value.

    Returns:
        str | None: The `/DA` string, or None when the value is not a string.
    """
    if isinstance(default_appearance, NameObject):
        return None
    if isinstance(default_appearance, bytes):
        return default_appearance.decode("latin-1")
    if isinstance(default_appearance, str):
        return default_appearance

    return None


def _read_operations(
    default_appearance: object, relaxed: bool = False
) -> Tuple[str, List[_Operation]]:
    """
    Reads a resolved `/DA` value and its operations, without raising.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.
        relaxed (bool): Whether to read the string the way the module
            docstring describes. Defaults to False.

    Returns:
        Tuple[str, List[_Operation]]: The value, as `_decode` gives it, and
            its operations in order, both empty when the value isn't a string
            or can't be read.
    """
    text = _decode(default_appearance)
    if text is not None:
        with suppress(ValueError):
            return text, _parse(text, "default appearance", relaxed)
    return "", []


def _rewrite(
    default_appearance: object,
    change: str,
    get_replacements: Callable[[str, List[_Operation]], List[tuple]],
    relaxed: bool = False,
) -> str | bytes:
    """
    Replaces parts of a resolved `/DA` value, keeping its type.

    A byte string is read as `_decode` describes, and the result is encoded
    the same way, so the bytes outside the replaced parts don't change.

    Args:
        default_appearance (object): The resolved `/DA` value.
        change (str): What is being changed, such as `font size`, for errors.
        get_replacements (Callable[[str, List[_Operation]], List[tuple]]):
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
    text = _decode(default_appearance)
    if text is None:
        msg = f"Cannot change the {change}: the field's /DA is not a string."
        # malformed PDF data, raised like every other /DA error
        raise UnsupportedFeatureValueError(msg)

    operations = _parse(text, change, relaxed)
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
    match = _TOKEN_PATTERN.fullmatch(font)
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


def _get_name(default_appearance: object, name: str) -> str:
    """
    Gets a name read from a default appearance, as viewers compare it.

    Viewers compare names by their bytes. Escapes such as `#31` are decoded,
    so `/F1` and `/F#31` are the same name. The name is first turned back
    into the bytes of the PDF string it came from:

    - A byte string was read as Latin-1, so it is encoded as Latin-1.
    - pypdf reads a text string in PDFDocEncoding, so it is encoded that way.
      If it has characters that PDFDocEncoding doesn't have, which happens
      when pypdf read it as UTF-16, it is encoded as UTF-8.

    The bytes are then read as UTF-8, with a surrogate for each byte that
    isn't UTF-8, the way pikepdf reads names. So the name is the same as its
    key in the PDF's resources, such as a font's.

    Args:
        default_appearance (object): The resolved `/DA` value that the name
            was read from.
        name (str): The name, as it is written in the `/DA`, such as `/F#31`.

    Returns:
        str: The name, such as `/F1`.
    """
    if isinstance(default_appearance, bytes):
        result = name.encode("latin-1")
    else:
        try:
            result = encode_pdfdocencoding(name)
        except UnicodeEncodeError:
            result = name.encode("utf-8", "replace")
    return NameObject.unnumber(result).decode("utf-8", "surrogateescape")


def _get_named_fonts(
    default_appearance: object, text: str, operations: List[_Operation]
) -> List[Tuple[_Token, str]]:
    """
    Gets the font of each `Tf` operation with a font name and a size.

    A font written without its slash isn't a name, so it is left out.

    Args:
        default_appearance (object): The resolved `/DA` value.
        text (str): The `/DA` string, as `_decode` reads the value.
        operations (List[_Operation]): Its operations, read with `relaxed`.

    Returns:
        List[Tuple[_Token, str]]: Each font operand, and its name, as
            `_get_name` gives it.
    """
    fonts = [
        each.operands[0]
        for each in operations
        if each.operator == _FONT_OPERATOR
        and len(each.operands) == 2
        and each.operands[0].kind == "name"
    ]
    return [
        (font, _get_name(default_appearance, text[font.start : font.end]))
        for font in fonts
    ]


def rename_fonts(default_appearance: object, renamed: Dict[str, str]) -> str | bytes:
    """
    Renames fonts in a default appearance.

    The string is read the way the module docstring describes. Each `Tf` with
    a font name and a size gets the new name of its font, if `renamed` has
    one. All of them change at once, so a new name isn't renamed again. The
    rest of the string stays as it is, including broken `Tf` operations.

    Args:
        default_appearance (object): The resolved `/DA` value.
        renamed (Dict[str, str]): The new name of each font, by its name as
            `read_font_names` gives it. A new name is written as a PDF name,
            such as `/My#20Font`.

    Returns:
        str | bytes: The `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If a new name that it writes can't be written in a `/DA`,
            as `_check_font_name` describes, or the `/DA` can't be read.
    """

    def get_replacements(text: str, operations: List[_Operation]) -> List[tuple]:
        result = [
            (font.start, font.end, renamed[name])
            for font, name in _get_named_fonts(default_appearance, text, operations)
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
    default_appearance: str, operations: List[_Operation], color: str
) -> List[tuple]:
    """
    Gets the replacements that change the fill color of a default appearance.

    Args:
        default_appearance (str): The `/DA` string, for errors.
        operations (List[_Operation]): Its operations.
        color (str): The `rg` operation that sets the new color.

    Returns:
        List[tuple]: The `(start, end, text)` replacements.

    Raises:
        ValueError: If a gray, RGB, or CMYK fill color operation doesn't have
            the number of numeric operands it takes.
    """
    replacements = []
    last = None
    for each in operations:
        if each.operator not in _FILL_COLOR_OPERATORS:
            continue
        last = each
        count = _COLOR_OPERAND_COUNTS.get(each.operator)
        if count is None:
            continue
        if not _has_color_operands(each):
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
    elif last.operator not in _COLOR_OPERAND_COUNTS:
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
    color = " ".join(_format_number(each) for each in font_color) + f" {_RGB_OPERATOR}"

    return _rewrite(
        default_appearance,
        "font color",
        lambda text, operations: _get_color_replacements(text, operations, color),
    )


class TextStyle(NamedTuple):
    """
    The font, font size, and font color that a default appearance sets.

    Attributes:
        font (Optional[str]): The font resource name, as the `/DA` writes it,
            such as `/Helv` or `/My#20Font`.
        font_size (Optional[float]): The font size, where 0 sizes the text to
            fit.
        font_color (Optional[tuple]): The fill color, as an RGB tuple.
    """

    font: Optional[str]
    font_size: Optional[float]
    font_color: Optional[tuple]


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
    text, operations = _read_operations(default_appearance)

    fonts = [each for each in operations if each.operator == _FONT_OPERATOR]
    if fonts and _has_font_and_size(fonts[-1]):
        name, size = fonts[-1].operands
        font = text[name.start : name.end]
        font_size = _read_number(text[size.start : size.end])

    colors = [each for each in operations if each.operator in _FILL_COLOR_OPERATORS]
    if (
        colors
        and colors[-1].operator in _COLOR_OPERAND_COUNTS
        and _has_color_operands(colors[-1])
    ):
        font_color = _read_rgb_color(text, colors[-1])

    return TextStyle(font, font_size, font_color)


class TextColors(NamedTuple):
    """
    The color operations of a default appearance.

    Attributes:
        operations (List[str]): The color operations, as the `/DA` writes
            them.
        resources (List[Tuple[str, str]]): The resources they name, each as
            its category, `/ColorSpace` or `/Pattern`, and its name, as
            `_get_name` gives it. A device color space, such as `/DeviceRGB`,
            isn't a resource.
    """

    operations: List[str]
    resources: List[Tuple[str, str]]


class DrawingStyle(NamedTuple):
    """
    The font, font size, and colors that a default appearance draws text with.

    Attributes:
        font (str): The font resource name, as `_get_name` gives it, such as
            `/F1` for `/F#31`.
        font_operand (str): The font operand, as the `/DA` writes it.
        font_size (float): The font size, where 0 sizes the text to fit.
        colors (TextColors): The color operations and the resources they name.
    """

    font: str
    font_operand: str
    font_size: float
    colors: TextColors


def read_drawing_style(default_appearance: object) -> Optional[DrawingStyle]:
    """
    Reads how a default appearance draws text, for drawing the text with it.

    The last `Tf` operation sets the font and font size, as for
    `read_default_appearance`. The color operations are kept as they are
    written, including a color set through a color space, with the color
    spaces and patterns they name.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.

    Returns:
        Optional[DrawingStyle]: The font, font size, and color operations, or
            None when the value isn't a string or can't be read, has no `Tf`
            with a font name and a numeric size, or has another operation,
            such as character spacing (`Tc`), which changes how wide the
            text is.
    """
    text, operations = _read_operations(default_appearance)
    fonts = [each for each in operations if each.operator == _FONT_OPERATOR]
    if (
        not fonts
        or not _has_font_and_size(fonts[-1])
        or fonts[-1].operands[0].kind != "name"
        or any(
            each.operator not in _COLOR_OPERATORS | {_FONT_OPERATOR}
            for each in operations
        )
    ):
        return None

    name, size = fonts[-1].operands
    font = text[name.start : name.end]
    return DrawingStyle(
        _get_name(default_appearance, font),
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
    text, operations = _read_operations(default_appearance)
    return _get_colors(default_appearance, text, operations)


def sets_fill_color_space(colors: List[str]) -> bool:
    """
    Tells whether color operations set the fill color space.

    An operation that sets it also sets the fill color, so text drawn after
    them doesn't keep the fill color that earlier operations set. `sc` and
    `scn` alone set a color in the current fill color space.

    Args:
        colors (List[str]): The color operations, as `TextColors` gives them.

    Returns:
        bool: True when one of them is `g`, `rg`, `k` or `cs`.
    """
    return any(each.split()[-1] in _FILL_SPACE_OPERATORS for each in colors)


def _get_colors(
    default_appearance: object, text: str, operations: List[_Operation]
) -> TextColors:
    """
    Gets the color operations of a default appearance and what they name.

    Args:
        default_appearance (object): The resolved `/DA` value, for the names.
        text (str): The value, as `_decode` gives it.
        operations (List[_Operation]): Its operations.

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
    default_appearance: object, text: str, operations: List[_Operation]
) -> List[Tuple[str, str]]:
    """
    Gets the color spaces and patterns that a default appearance names.

    Args:
        default_appearance (object): The resolved `/DA` value, for the names.
        text (str): The value, as `_decode` gives it.
        operations (List[_Operation]): Its operations.

    Returns:
        List[Tuple[str, str]]: Each resource's category and name, as
            `TextColors` describes, in order.
    """
    resources = []
    for each in operations:
        category = _COLOR_RESOURCES.get(each.operator)
        for operand in each.operands:
            if category is None or operand.kind != "name":
                continue
            name = _get_name(default_appearance, text[operand.start : operand.end])
            if category == Pattern or name not in _COLOR_SPACE_FAMILIES:
                resources.append((category, name))
    return resources


def read_font_names(default_appearance: object) -> List[str]:
    """
    Reads the names of the fonts that a default appearance names.

    The string is read the way the module docstring describes. So
    `/F1 12 Tf {0} 0 g` names `/F1`, although `read_default_appearance` reads
    no font from it.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.

    Returns:
        List[str]: The name of the font of each `Tf` with a font name and a
            size, in order and without repeats, as `_get_name` gives it, such
            as `/F1` for `/F#31`. It is empty when there is none, or the value
            can't be read.
    """
    text, operations = _read_operations(default_appearance, relaxed=True)
    fonts = _get_named_fonts(default_appearance, text, operations)
    return list(dict.fromkeys(name for _, name in fonts))


def _read_rgb_color(default_appearance: str, operation: _Operation) -> tuple:
    """
    Reads a gray, RGB, or CMYK fill color operation as an RGB color.

    The components are computed as exact fractions, so the result doesn't
    depend on the caller's decimal context.

    Args:
        default_appearance (str): The `/DA` string.
        operation (_Operation): A `g`, `rg`, or `k` operation with its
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
