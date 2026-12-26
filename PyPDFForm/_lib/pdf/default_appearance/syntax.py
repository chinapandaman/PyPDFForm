"""
Read a default appearance (`/DA`) as content stream operations.

A default appearance is a sequence of PDF content stream operations, such as
`/Helv 12 Tf 0 g`, that sets the font, font size, and color of a field's text.
It is read as tokens rather than split on spaces, so line breaks, repeated
spaces, comments, array operands such as a dash pattern, and operations in any
order are understood.

Viewers such as Poppler are less strict. `reads.read_font_names` reads the
fonts that a string names, and `edits.rename_fonts` renames them. Both read the
string this way, which is called relaxed:

- A character that can't start a token is skipped, such as `{`.
- A closing bracket with nothing to close is skipped.
- Extra operands at the end are skipped.
- A `<` starts a string up to the next `>`, even if what's inside isn't hex.
- A `Tf` uses the two operands just before it. The size can be anything.
- Every `Tf` with a font name and a size counts. Viewers use the one in effect
  at the end, which a `Q` can bring back from before its `q`. The `font`
  property reads the last one. Renaming them all keeps both on their fonts.

Style changes and `reads.read_default_appearance` don't read this way.
"""

import re
from collections.abc import Iterator
from contextlib import suppress
from typing import NamedTuple

from pypdf.generic import NameObject, encode_pdfdocencoding

from ...core.errors import UnsupportedFeatureValueError

# PDF whitespace, a comment, a name, a run of other characters that aren't
# delimiters, such as a number or an operator, an array or dictionary
# bracket, a hexadecimal string, or the start of a literal string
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
# a hexadecimal string with characters that aren't hex digits, which viewers
# such as Poppler still read as one string, up to the next >
_RELAXED_HEX_PATTERN = re.compile(r"(?P<hex><[^>]*>)")
# the closing bracket of each array or dictionary bracket, and the kind of
# the operand it encloses
_CONTAINERS = {"[": ("]", "array"), "<<": (">>", "dictionary")}
# ASCII digits only, since \d also matches the digits of other scripts
NUMBER_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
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
FONT_OPERATOR = "Tf"
RGB_OPERATOR = "rg"
# the gray, RGB, and CMYK fill color operators, and the operands each takes
COLOR_OPERAND_COUNTS = {"g": 1, RGB_OPERATOR: 3, "k": 4}
# every operator that changes the fill color, including through a color space
FILL_COLOR_OPERATORS = frozenset({"cs", "sc", "scn", *COLOR_OPERAND_COUNTS})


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


class Operation(NamedTuple):
    """
    An operator and the operands before it.

    Attributes:
        operator (str): The operator, such as `Tf`.
        end (int): The index after the operator.
        operands (list[_Token]): Its operands, in order.
    """

    operator: str
    end: int
    operands: list[_Token]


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
    containers: list[tuple[str, int]] = []
    position = 0
    while position < len(default_appearance):
        match = TOKEN_PATTERN.match(default_appearance, position)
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


def _closes_other(match: re.Match[str], containers: list[tuple[str, int]]) -> bool:
    """
    Checks whether a token is a bracket that doesn't close the innermost container.

    Args:
        match (re.Match[str]): The token.
        containers (list[tuple[str, int]]): The open arrays and dictionaries,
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
    match: re.Match[str] | None,
    change: str,
    relaxed: bool,
) -> int:
    """
    Skips a character or token that can't come where it is.

    Args:
        default_appearance (str): The `/DA` string.
        position (int): The index where it starts.
        match (re.Match[str] | None): The token, or None for a character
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
    match: re.Match[str], start: int, end: int, containers: list[tuple[str, int]]
) -> _Token | None:
    """
    Reads a token outside any container, and follows arrays and dictionaries.

    Args:
        match (re.Match[str]): The token, which can come where it is.
        start (int): The index of its first character.
        end (int): The index after its last character.
        containers (list[tuple[str, int]]): The open arrays and dictionaries,
            changed in place when the token opens or closes one.

    Returns:
        _Token | None: The operator or operand, a whole array or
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
) -> re.Match[str] | None:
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
        re.Match[str] | None: The string, or None when the position has no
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
    if NUMBER_PATTERN.fullmatch(text):
        return "number"

    return "operator" if text in _OPERATORS else "word"


def parse(
    default_appearance: str, change: str, relaxed: bool = False
) -> list[Operation]:
    """
    Reads the operations of a default appearance string.

    Args:
        default_appearance (str): The `/DA` string.
        change (str): What is being changed, such as `font size`, for errors.
        relaxed (bool): Whether to read the string the way the module
            docstring describes, instead of raising. Defaults to False.

    Returns:
        list[Operation]: The operations, in order.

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
            if relaxed and operator == FONT_OPERATOR:
                operands = operands[-2:]
            operations.append(Operation(operator, token.end, operands))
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


def has_font_and_size(operation: Operation) -> bool:
    """
    Checks whether a `Tf` operation has a font followed by a numeric size.

    Args:
        operation (Operation): The `Tf` operation.

    Returns:
        bool: True if its operands are a font, with or without its slash, and
            a number.
    """
    return (
        len(operation.operands) == 2
        and operation.operands[0].kind in ("name", "word")
        and operation.operands[1].kind == "number"
    )


def has_color_operands(operation: Operation) -> bool:
    """
    Checks whether a gray, RGB, or CMYK fill color operation has its operands.

    Args:
        operation (Operation): A `g`, `rg`, or `k` operation.

    Returns:
        bool: True if it has the number of numeric operands it takes.
    """
    return len(operation.operands) == COLOR_OPERAND_COUNTS[operation.operator] and all(
        operand.kind == "number" for operand in operation.operands
    )


def decode(default_appearance: object) -> str | None:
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


def read_operations(
    default_appearance: object, relaxed: bool = False
) -> tuple[str, list[Operation]]:
    """
    Reads a resolved `/DA` value and its operations, without raising.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.
        relaxed (bool): Whether to read the string the way the module
            docstring describes. Defaults to False.

    Returns:
        tuple[str, list[Operation]]: The value, as `decode` gives it, and
            its operations in order, both empty when the value isn't a string
            or can't be read.
    """
    text = decode(default_appearance)
    if text is not None:
        with suppress(ValueError):
            return text, parse(text, "default appearance", relaxed)
    return "", []


def get_name(default_appearance: object, name: str) -> str:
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


def get_named_fonts(
    default_appearance: object, text: str, operations: list[Operation]
) -> list[tuple[_Token, str]]:
    """
    Gets the font of each `Tf` operation with a font name and a size.

    A font written without its slash isn't a name, so it is left out.

    Args:
        default_appearance (object): The resolved `/DA` value.
        text (str): The `/DA` string, as `decode` reads the value.
        operations (list[Operation]): Its operations, read with `relaxed`.

    Returns:
        list[tuple[_Token, str]]: Each font operand, and its name, as
            `get_name` gives it.
    """
    fonts = [
        each.operands[0]
        for each in operations
        if each.operator == FONT_OPERATOR
        and len(each.operands) == 2
        and each.operands[0].kind == "name"
    ]
    return [
        (font, get_name(default_appearance, text[font.start : font.end]))
        for font in fonts
    ]
