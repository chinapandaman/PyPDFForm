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

Viewers such as Poppler are less strict, so fonts can also be read and
renamed with `relaxed`. It works like this:

- A character that can't start a token is skipped, such as `{`.
- A closing bracket with nothing to close is skipped.
- Extra operands at the end are skipped.
- A `<` starts a string up to the next `>`, even if what's inside isn't hex.
- Only the `Tf` in effect at the end counts. A `Q` brings back the font from
  before its matching `q`.
- A rename changes that `Tf`, and every other `Tf` that names the same font.
  `Tf`s that name other fonts, or that are broken, stay as they are.
- The size of a `Tf` can be anything. If it isn't a number, it reads as 0.

Style changes don't use it.
"""

import re
from collections.abc import Callable, Iterator
from contextlib import suppress
from decimal import Decimal
from fractions import Fraction
from typing import List, NamedTuple, Optional

from pypdf.generic import NameObject, encode_pdfdocencoding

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
_NUMBER_PATTERN = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)")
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
# q saves the graphics state, which includes the font, and Q brings it back
_SAVE_OPERATOR = "q"
_RESTORE_OPERATOR = "Q"
# the gray, RGB, and CMYK fill color operators, and the operands each takes
_COLOR_OPERAND_COUNTS = {"g": 1, _RGB_OPERATOR: 3, "k": 4}
# every operator that changes the fill color, including through a color space
_FILL_COLOR_OPERATORS = frozenset({"cs", "sc", "scn", *_COLOR_OPERAND_COUNTS})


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
        relaxed (bool): Whether to read the string the way viewers such as
            Poppler do, instead of raising. It reads a `<` as the start of a
            string, as `_match_token` describes. It skips a character that
            can't start a token, such as `{`, and a bracket that doesn't close
            the innermost open array or dictionary. Defaults to False.

    Yields:
        _Token: Each operator and operand, in order.

    Raises:
        ValueError: If the string has an unclosed string, array, or
            dictionary. Unless `relaxed` is True, also if it has a character
            that can't start a token, or a bracket that doesn't close the
            innermost open array or dictionary.
    """
    containers: List[str] = []
    container_start = 0
    position = 0
    while position < len(default_appearance):
        match = _match_token(default_appearance, position, change, relaxed)
        if match is None or (
            match.lastgroup == "close"
            and (not containers or _CONTAINERS[containers[-1]][0] != match.group())
        ):
            if relaxed:
                position += 1 if match is None else len(match.group())
                continue
            msg = (
                f"Cannot change the {change}: /DA {default_appearance!r} has an "
                f"unexpected {default_appearance[position]!r}."
            )
            raise UnsupportedFeatureValueError(msg)

        start = match.start()
        position = (
            _skip_literal_string(default_appearance, position, change)
            if match.lastgroup == "string"
            else match.end()
        )
        if match.lastgroup == "open":
            if not containers:
                container_start = start
            containers.append(match.group())
        elif match.lastgroup == "close":
            kind = _CONTAINERS[containers.pop()][1]
            if not containers:
                yield _Token(kind, container_start, position)
        elif not containers and match.lastgroup in ("hex", "string"):
            yield _Token("string", start, position)
        elif not containers and match.lastgroup == "name":
            yield _Token("name", start, position)
        elif not containers and match.lastgroup == "word":
            yield _Token(_get_word_kind(match.group()), start, position)

    if containers:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} has an "
            f"unclosed {containers[-1]!r}."
        )
        raise UnsupportedFeatureValueError(msg)


def _match_token(
    default_appearance: str, position: int, change: str, relaxed: bool
) -> Optional[re.Match[str]]:
    """
    Matches the token that starts at a position of a default appearance.

    With `relaxed`, a `<` that starts neither a dictionary nor a valid
    hexadecimal string still starts a string, up to the next `>`. Viewers such
    as Poppler read it that way, so what is inside isn't read as operations.

    Args:
        default_appearance (str): The `/DA` string.
        position (int): The index where the token starts.
        change (str): What is being changed, such as `font size`, for errors.
        relaxed (bool): Whether to read a `<` as described above.

    Returns:
        Optional[re.Match[str]]: The match, or None when no token starts at
            the position.

    Raises:
        ValueError: If `relaxed` is True and a `<` has no `>` after it, which
            is an unclosed string.
    """
    match = _TOKEN_PATTERN.match(default_appearance, position)
    if match is None and relaxed and default_appearance[position] == "<":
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
        relaxed (bool): Whether to read the string the way viewers such as
            Poppler do, instead of raising. It skips what `_tokenize` skips,
            gives a `Tf` only the last two operands before it, and drops
            operands at the end that no operator uses. Defaults to False.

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


def _has_font_and_size(operation: _Operation, relaxed: bool = False) -> bool:
    """
    Checks whether a `Tf` operation has a font followed by a size.

    Args:
        operation (_Operation): The `Tf` operation.
        relaxed (bool): Whether the size can be any operand, such as `+` or
            `(x)`, since viewers such as Poppler still use the font then.
            Otherwise the size must be a number. Defaults to False.

    Returns:
        bool: True if its operands are a font, with or without its slash, and
            a size.
    """
    return (
        len(operation.operands) == 2
        and operation.operands[0].kind in ("name", "word")
        and (relaxed or operation.operands[1].kind == "number")
    )


def _get_active_font_operation(operations: List[_Operation]) -> Optional[_Operation]:
    """
    Gets the `Tf` operation that is in effect at the end of a default appearance.

    This is the last `Tf`, except that a `Q` brings back the `Tf` that was in
    effect at its matching `q`, as viewers such as Poppler do. A `Q` without a
    matching `q` does nothing.

    Args:
        operations (List[_Operation]): The operations of the `/DA` string.

    Returns:
        Optional[_Operation]: The operation, which may lack a font or a size,
            or None when no `Tf` is in effect.
    """
    active = None
    saved: List[Optional[_Operation]] = []
    for each in operations:
        if each.operator == _FONT_OPERATOR:
            active = each
        elif each.operator == _SAVE_OPERATOR:
            saved.append(active)
        elif each.operator == _RESTORE_OPERATOR and saved:
            active = saved.pop()

    return active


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
    default_appearance: str,
    operations: List[_Operation],
    change: str,
    relaxed: bool = False,
    value: object = None,
) -> List[_Operation]:
    """
    Gets the `Tf` operations of a default appearance string.

    Args:
        default_appearance (str): The `/DA` string.
        operations (List[_Operation]): Its operations.
        change (str): What is being changed, such as `font size`, for errors.
        relaxed (bool): Whether to get only the `Tf` operations that name the
            font in effect at the end. That font is the one viewers use, and
            `_get_active_font_operation` finds it. Other `Tf` operations that
            name the same font are included too. The `font` property reads the
            last `Tf`, so renaming them keeps it on the same font. Sizes can be
            any operand. `Tf` operations that name other fonts, or that are
            broken, are left out. Defaults to False.
        value (object): The resolved `/DA` value that the string was read
            from. With `relaxed`, names are compared by their bytes, as
            `get_name_bytes` gives them for this value. Defaults to None.

    Returns:
        List[_Operation]: The `Tf` operations, each with a font and a size.

    Raises:
        ValueError: If there is no `Tf` operation to return, or one doesn't
            have a font followed by a size. With `relaxed`, this applies to
            the `Tf` in effect.
    """
    if relaxed:
        active = _get_active_font_operation(operations)
        result = [] if active is None else [active]
    else:
        result = [each for each in operations if each.operator == _FONT_OPERATOR]
    if not result:
        msg = (
            f"Cannot change the {change}: /DA {default_appearance!r} has no "
            f"{_FONT_OPERATOR} operator."
        )
        raise UnsupportedFeatureValueError(msg)

    for each in result:
        if not _has_font_and_size(each, relaxed):
            msg = (
                f"Cannot change the {change}: the {_FONT_OPERATOR} operator of "
                f"/DA {default_appearance!r} needs a font and a font size."
            )
            raise UnsupportedFeatureValueError(msg)

    if relaxed:
        font = _get_font_name(value, default_appearance, result[0])
        result = [
            each
            for each in operations
            if each.operator == _FONT_OPERATOR
            and _has_font_and_size(each, relaxed)
            and _get_font_name(value, default_appearance, each) == font
        ]

    return result


def _get_font_name(value: object, text: str, operation: _Operation) -> bytes:
    """
    Gets the font name of a `Tf` operation, to compare it with another one.

    Args:
        value (object): The resolved `/DA` value.
        text (str): The `/DA` string, as `_decode` reads the value.
        operation (_Operation): A `Tf` operation with a font.

    Returns:
        bytes: The font name, as `get_name_bytes` gives it.
    """
    font = operation.operands[0]
    return get_name_bytes(value, text[font.start : font.end])


def get_name_bytes(default_appearance: object, name: str) -> bytes:
    """
    Gets the bytes of a name read from a default appearance.

    Viewers compare names by these bytes. Escapes such as `#31` are decoded,
    so `/F1` and `/F#31` give the same bytes.

    The name is turned back into the bytes of the PDF string it came from:

    - A byte string was read as Latin-1, so it is encoded as Latin-1.
    - pypdf reads a text string in PDFDocEncoding, so it is encoded that way.
      If it has characters that PDFDocEncoding doesn't have, which happens
      when pypdf read it as UTF-16, it is encoded as UTF-8.

    Args:
        default_appearance (object): The resolved `/DA` value that the name
            was read from.
        name (str): The name, as it is written in the `/DA`, such as `/F#31`.

    Returns:
        bytes: The name's bytes, such as `/F1`.
    """
    if isinstance(default_appearance, bytes):
        result = name.encode("latin-1")
    else:
        try:
            result = encode_pdfdocencoding(name)
        except UnicodeEncodeError:
            result = name.encode("utf-8", "replace")
    return NameObject.unnumber(result)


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
        relaxed (bool): Whether to read the string as `_parse` describes. What
            it skips is kept as it is. Defaults to False.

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
    relaxed: bool = False,
) -> str | bytes:
    """
    Replaces an operand of every `Tf` operation of a default appearance.

    Args:
        default_appearance (object): The resolved `/DA` value.
        change (str): What is being changed, such as `font size`, for errors.
        index (int): The operand to replace: 0 for the font, 1 for the size.
        replacement (str): The operand's new text.
        relaxed (bool): Whether to read the string as `_parse` describes, and
            replace the operand only in the `Tf` operations that
            `_get_font_operations` picks. Defaults to False.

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
            for each in _get_font_operations(
                text, operations, change, relaxed, default_appearance
            )
        ],
        relaxed,
    )


def change_font(
    default_appearance: object, font: str, relaxed: bool = False
) -> str | bytes:
    """
    Changes the font of every `Tf` operation of a default appearance.

    Args:
        default_appearance (object): The resolved `/DA` value.
        font (str): The font resource name, such as `/F1`.
        relaxed (bool): Whether to also change a string that viewers such as
            Poppler can read but this module can't, such as
            `/F1 12 Tf 0 g 0 0` or `/F1 12 Tf {0} 0 g`. The font changes in
            the `Tf` in effect at the end, which viewers use. It also changes
            in every other `Tf` that names the same font. Everything else stays
            as it is, including the sizes. Style changes leave this off and
            reject such a string. Defaults to False.

    Returns:
        str | bytes: The changed `/DA`, as bytes when it was a byte string.

    Raises:
        ValueError: If the font is not a single PDF name written in ASCII, such
            as one with a space or a character outside ASCII, which a name
            writes as an escape such as `#20`, or has a `#` that isn't followed
            by two hex digits, or `#00`, or the `/DA` can't be read or has no
            `Tf` operation with a font and a numeric size.
    """
    # pypdf writes a /DA with characters outside its text encoding as UTF-16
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

    return _replace_font_operands(default_appearance, "font", 0, font, relaxed)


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


def read_default_appearance(
    default_appearance: object, relaxed: bool = False
) -> TextStyle:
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

    Viewers such as Poppler are less strict. They still use the font in
    `/F1 12 Tf 0 g 0 0`, which has extra operands at the end, and in
    `/F1 12 Tf {0} 0 g`, which has characters that can't start a token. By
    default, such a string sets none of them here. With `relaxed`, it is read
    the way those viewers read it:

    - The string is read as `_parse` describes.
    - The font and size come from the `Tf` in effect at the end, as
      `_get_active_font_operation` finds it. So a `Q` brings back the font from
      before its matching `q`.
    - The size can be anything, such as `+` or `(x)`. If it isn't a number,
      it reads as 0.

    Args:
        default_appearance (object): The resolved `/DA` value, or None.
        relaxed (bool): Whether to read the string the way viewers such as
            Poppler do. Defaults to False.

    Returns:
        TextStyle: The font, font size, and font color, each None when the
            `/DA` doesn't set it.
    """
    font = font_size = font_color = None
    text = _decode(default_appearance)
    if text is None:
        return TextStyle(font, font_size, font_color)

    operations = []
    with suppress(ValueError):
        operations = _parse(text, "default appearance", relaxed)

    if relaxed:
        operation = _get_active_font_operation(operations)
    else:
        fonts = [each for each in operations if each.operator == _FONT_OPERATOR]
        operation = fonts[-1] if fonts else None
    if operation is not None and _has_font_and_size(operation, relaxed):
        name, size = operation.operands
        font = text[name.start : name.end]
        # viewers such as Poppler read a size that isn't a number as 0
        font_size = (
            _read_number(text[size.start : size.end]) if size.kind == "number" else 0
        )

    colors = [each for each in operations if each.operator in _FILL_COLOR_OPERATORS]
    if (
        colors
        and colors[-1].operator in _COLOR_OPERAND_COUNTS
        and _has_color_operands(colors[-1])
    ):
        font_color = _read_rgb_color(text, colors[-1])

    return TextStyle(font, font_size, font_color)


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
