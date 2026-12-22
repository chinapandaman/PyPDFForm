# -*- coding: utf-8 -*-
"""
Finds the variable text sections of an appearance stream in its bytes.

A text field or dropdown's appearance draws its value in a section marked
`/Tx BMC … EMC`. The bytes outside the section, such as a border and
background, are kept as they are, since parsing a content stream and writing
it again can change how its numbers are written. What they leave set, such as
a fill color, can be set back before a new value is drawn in the section.
"""

import re
from collections.abc import Iterator
from typing import Optional

from .default_appearance import sets_fill_color_space

_WHITESPACE = b"\x00\t\n\x0c\r "
# the bytes that end a name, number or operator
_TOKEN_ENDS = _WHITESPACE + b"()<>[]{}/%"
# operators that can draw a field's value
_VALUE_OPERATORS = {b"BT", b"Tj", b"TJ", b"'", b'"', b"Do", b"sh", b"BI"}
# yielded for a string without an end, which takes in any text after it
_OPEN_STRING = b"("
# operators that set character or word spacing, horizontal scaling, text rise
# or the text rendering mode, which `"` sets with word and character spacing
_TEXT_STATE_OPERATORS = {b"Tc", b"Tw", b"Tz", b"Ts", b"Tr", b'"'}
# the operations that set each of them back to its initial value
_TEXT_STATE_RESETS = (b"0 Tc", b"0 Tw", b"100 Tz", b"0 Ts", b"0 Tr")
_FILL_COLOR_OPERATORS = {b"g", b"rg", b"k", b"cs", b"sc", b"scn"}
# a number, with ASCII digits as in `default_appearance`
_NUMBER = re.compile(rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")


def _tokens(data: bytes) -> Iterator[tuple[bytes, int, int]]:
    """
    Yields the tokens of a content stream.

    Comments are skipped. A string is one token, and so is the data of an
    inline image, which is yielded as its closing `EI`. A string without an
    end is yielded as `_OPEN_STRING`, and is the last token.

    Args:
        data (bytes): The content stream.

    Yields:
        tuple[bytes, int, int]: Each token with its start and end offsets.
    """
    index, size = 0, len(data)
    while index < size:
        byte = data[index]
        if byte in _WHITESPACE:
            index += 1
            continue
        if byte == ord("%"):
            index = _end_of_comment(data, index)
            continue
        start = index
        end = _end_of_token(data, index)
        if end is None:
            yield _OPEN_STRING, start, size
            return
        index = end
        token = data[start:index]
        yield token, start, index
        if token == b"ID":
            index = yield from _inline_image_end(data, index)


def _end_of_comment(data: bytes, index: int) -> int:
    """
    Finds the end of a comment, which runs to the end of its line.

    Args:
        data (bytes): The content stream.
        index (int): The offset of the comment's `%`.

    Returns:
        int: The offset of the line break after it, or the end of the data.
    """
    size = len(data)
    while index < size and data[index] not in b"\r\n":
        index += 1
    return index


def _end_of_token(data: bytes, index: int) -> Optional[int]:
    """
    Finds the end of a token that isn't whitespace or a comment.

    Args:
        data (bytes): The content stream.
        index (int): The offset of the token's first byte.

    Returns:
        Optional[int]: The offset after the token, or None for a string
            without an end.
    """
    byte = data[index]
    if byte == ord("("):
        return _end_of_string(data, index)
    if data.startswith((b"<<", b">>"), index):
        return index + 2
    if byte == ord("<"):
        found = data.find(b">", index)
        return None if found < 0 else found + 1
    if byte in b"[]{}>)":
        return index + 1
    end, size = index + 1, len(data)
    while end < size and data[end] not in _TOKEN_ENDS:
        end += 1
    return end


def _end_of_string(data: bytes, index: int) -> Optional[int]:
    """
    Finds the end of a literal string, which can hold balanced parentheses.

    Args:
        data (bytes): The content stream.
        index (int): The offset of the string's opening parenthesis.

    Returns:
        Optional[int]: The offset after its closing parenthesis, or None when
            the data ends first.
    """
    depth = 0
    while index < len(data):
        byte = data[index]
        if byte == ord("\\"):
            index += 2
            continue
        depth += byte == ord("(")
        depth -= byte == ord(")")
        index += 1
        if depth == 0:
            return index
    return None


def _inline_image_end(data: bytes, index: int) -> Iterator[tuple[bytes, int, int]]:
    """
    Skips the data of an inline image, which ends at whitespace, `EI` and whitespace.

    Args:
        data (bytes): The content stream.
        index (int): The offset after the image's `ID`.

    Yields:
        tuple[bytes, int, int]: The closing `EI` with its offsets, if found.

    Returns:
        int: The offset after `EI`, or the end of the data.
    """
    search = index + 1
    while (found := data.find(b"EI", search)) >= 0:
        after = found + 2
        if data[found - 1] in _WHITESPACE and (
            after == len(data) or data[after] in _WHITESPACE
        ):
            yield b"EI", found, after
            return after
        search = found + 1
    return len(data)


def _find_variable_texts(data: bytes) -> list[tuple[int, int]]:
    """
    Finds the content of each of a drawing's variable text sections.

    Other marked content, such as `/Artifact BMC … EMC`, isn't a section,
    and neither is marked content in a section.

    Args:
        data (bytes): The content stream.

    Returns:
        list[tuple[int, int]]: The offset after each `/Tx BMC` and the offset
            of its matching `EMC`, or the end of the data when it has none,
            empty when the drawing has no section.
    """
    sections, previous, start, depth = [], b"", None, 0
    for token, begin, end in _tokens(data):
        if start is None:
            if token == b"BMC" and previous == b"/Tx":
                start, depth = end, 1
        elif token in (b"BMC", b"BDC"):
            depth += 1
        elif token == b"EMC":
            depth -= 1
            if depth == 0:
                sections.append((start, begin))
                start = None
        previous = token
    return sections if start is None else [*sections, (start, len(data))]


def sets_text_state(data: bytes) -> bool:
    """
    Tells whether a drawing can change the text state its value is drawn in.

    The text state is part of the graphics state, so neither `q` nor `BT`
    resets it, and the value is drawn in the state the operations before its
    section leave.

    Args:
        data (bytes): The content stream.

    Returns:
        bool: True when an operation before the first variable text section,
            or anywhere in a drawing without one, sets character or word
            spacing, horizontal scaling, text rise or the text rendering
            mode.
    """
    return _sets_before_section(data, _TEXT_STATE_OPERATORS)


def sets_fill_color(data: bytes) -> bool:
    """
    Tells whether a drawing can change the fill color its value is drawn in.

    Like the text state, as `sets_text_state` describes, the value is drawn
    in the fill color the operations before its section leave.

    Args:
        data (bytes): The content stream.

    Returns:
        bool: True when an operation before the first variable text section,
            or anywhere in a drawing without one, sets the fill color or the
            fill color space.
    """
    return _sets_before_section(data, _FILL_COLOR_OPERATORS)


def _sets_before_section(data: bytes, operators: set[bytes]) -> bool:
    """
    Tells whether one of some operators comes before a drawing's first section.

    Args:
        data (bytes): The content stream.
        operators (set[bytes]): The operators.

    Returns:
        bool: True when one of them comes before the first variable text
            section, or anywhere in a drawing without one.
    """
    previous = b""
    for token, _, _ in _tokens(data):
        if token == b"BMC" and previous == b"/Tx":
            return False
        if token in operators:
            return True
        previous = token
    return False


def get_state_resets(
    colors: list[str], reset_text_state: bool, reset_fill_color: bool
) -> list[bytes]:
    """
    Writes the operations that set back what a kept border and background set.

    An appearance's border and background can leave a fill color and text
    state set before its variable text section, and neither `q` nor `BT`
    resets them.

    Args:
        colors (list[str]): The color operations the text is drawn with, as
            `TextColors` gives them.
        reset_text_state (bool): Whether to set character and word spacing,
            horizontal scaling, text rise and the text rendering mode back to
            their initial values, for an appearance whose border and
            background set them, as `sets_text_state` tells.
        reset_fill_color (bool): Whether to draw the text in black unless its
            own color operations set the fill color space, as
            `sets_fill_color_space` describes, for an appearance whose border
            and background can set another fill color.

    Returns:
        list[bytes]: The operations, each without a line break.
    """
    resets: list[bytes] = list(_TEXT_STATE_RESETS) if reset_text_state else []
    if reset_fill_color and not sets_fill_color_space(colors):
        resets.append(b"0 g")
    return resets


def font_operations(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """
    Follows font changes up to the first value qpdf draws with `Tj`.

    A font set before the variable text section still applies inside it.
    Text in the decoration doesn't end the search. Strings, arrays and
    dictionaries can contain operator names or swallow the rest of the
    stream when left open.

    Args:
        data (bytes): The generated appearance stream.

    Yields:
        tuple[bytes, bytes]: Font operations, the section's opening `BMC`
            and the first `Tj` if reached. The second item is the resource
            name for `Tf` or `gs`, empty otherwise. A `Tf` without a name
            and numeric size also gives an empty name.
    """
    first = previous = b""
    inside = False
    depth = 0
    for token, _, _ in _tokens(data):
        if token in (b"[", b"<<"):
            depth += 1
        if depth:
            depth -= token in (b"]", b">>")
            first = previous = b""
            continue
        if token == b"BMC" and previous == b"/Tx":
            inside = True
            yield token, b""
        elif inside and token == b"Tj":
            yield token, b""
            break
        elif token in (b"q", b"Q"):
            yield token, b""
        elif token == b"Tf":
            yield token, _get_font_name(first, previous)
        elif token == b"gs" and previous.startswith(b"/"):
            yield token, previous
        first, previous = previous, token


def _get_font_name(name: bytes, size: bytes) -> bytes:
    """
    Gets the font name that a `Tf` sets.

    Args:
        name (bytes): The token two before the `Tf`.
        size (bytes): The token just before the `Tf`.

    Returns:
        bytes: The name, or empty unless it is a name and `size` a number.
    """
    if name.startswith(b"/") and _NUMBER.fullmatch(size):
        return name
    return b""


def read_variable_text(data: bytes) -> Optional[bytes]:
    """
    Reads the operations in a drawing's first variable text section.

    Args:
        data (bytes): The content stream.

    Returns:
        Optional[bytes]: The operations, without the whitespace before them,
            or None when the drawing has no section.
    """
    sections = _find_variable_texts(data)
    if not sections:
        return None
    start, end = sections[0]
    return data[start:end].lstrip(_WHITESPACE)


def empty_variable_text(data: bytes) -> Optional[bytes]:
    """
    Empties the variable text sections of a drawing, keeping the rest.

    A drawing without a section gets an empty one after it if it draws only
    paths, as a border or background does.

    Args:
        data (bytes): The content stream.

    Returns:
        Optional[bytes]: The drawing with empty sections, or None when
            `replace_variable_text` can't replace its value.
    """
    return replace_variable_text(data, b"")


def replace_variable_text(data: bytes, content: bytes) -> Optional[bytes]:
    """
    Replaces the value a drawing draws, keeping the rest.

    The content goes in the first variable text section, and the other
    sections are emptied. A drawing without a section gets one after it if
    it draws only paths, as a border or background does.

    Args:
        data (bytes): The content stream.
        content (bytes): The operations that draw the new value, empty or
            ending in a line break.

    Returns:
        Optional[bytes]: The drawing with the content, or None when it has no
            section and can draw a value, since the value can't be told apart
            from the decoration, or when it ends in a string without an end,
            which would take in the section.
    """
    sections = _find_variable_texts(data)
    if not sections:
        unsafe = _VALUE_OPERATORS | {_OPEN_STRING}
        if any(token in unsafe for token, _, _ in _tokens(data)):
            return None
        # a comment runs to the end of its line
        separator = b"" if not data or data[-1] in b"\r\n" else b"\n"
        return data + separator + b"/Tx BMC\n" + content + b"EMC\n"
    parts, position = [], 0
    for start, end in sections:
        parts += [data[position:start], b"\n" + content]
        position, content = end, b""
    closing = b"" if position < len(data) else b"EMC\n"
    return b"".join(parts) + data[position:] + closing
