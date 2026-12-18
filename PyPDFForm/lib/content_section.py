# -*- coding: utf-8 -*-
"""
Finds the variable text section of an appearance stream in its bytes.

A text field or dropdown's appearance draws its value in a section marked
`/Tx BMC … EMC`. The bytes outside the section, such as a border and
background, are kept as they are, since parsing a content stream and writing
it again can change how its numbers are written.
"""

from collections.abc import Iterator
from typing import Optional

_WHITESPACE = b"\x00\t\n\x0c\r "
_DELIMITERS = b"()<>[]{}/%"
# operators that can draw a field's value
_VALUE_OPERATORS = {b"BT", b"Tj", b"TJ", b"'", b'"', b"Do", b"sh", b"BI"}
# yielded for a string without an end, which takes in any text after it
_OPEN_STRING = b"("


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
        start = index
        if byte == ord("%"):
            while index < size and data[index] not in b"\r\n":
                index += 1
            continue
        if byte == ord("("):
            end = _end_of_string(data, index)
        elif data.startswith((b"<<", b">>"), index):
            end = index + 2
        elif byte == ord("<"):
            found = data.find(b">", index)
            end = None if found < 0 else found + 1
        elif byte in b"[]{}>)":
            end = index + 1
        else:
            end = index + 1
            while end < size and data[end] not in _WHITESPACE + _DELIMITERS:
                end += 1
        if end is None:
            yield _OPEN_STRING, start, size
            return
        index = end
        token = data[start:index]
        yield token, start, index
        if token == b"ID":
            index = yield from _inline_image_end(data, index)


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


def _find_variable_text(data: bytes) -> Optional[tuple[int, int]]:
    """
    Finds the content of a drawing's first variable text section.

    Args:
        data (bytes): The content stream.

    Returns:
        Optional[tuple[int, int]]: The offset after `/Tx BMC` and the offset of
            its matching `EMC`, or the end of the data when it has none. None
            when the drawing has no such section.
    """
    previous, start, depth = b"", None, 0
    for token, begin, end in _tokens(data):
        if start is None:
            if token == b"BMC" and previous == b"/Tx":
                start, depth = end, 1
        elif token in (b"BMC", b"BDC"):
            depth += 1
        elif token == b"EMC":
            depth -= 1
            if depth == 0:
                return start, begin
        previous = token
    return None if start is None else (start, len(data))


def empty_variable_text(data: bytes) -> Optional[bytes]:
    """
    Empties the variable text section of a drawing, keeping the rest.

    A drawing without the section gets an empty one after it if it draws
    only paths, as a border or background does.

    Args:
        data (bytes): The content stream.

    Returns:
        Optional[bytes]: The drawing with an empty section, or None when it
            has no section and can draw a value, since the value can't be told
            apart from the decoration, or ends in a string without an end,
            which would take in the section.
    """
    section = _find_variable_text(data)
    if section is None:
        unsafe = _VALUE_OPERATORS | {_OPEN_STRING}
        if any(token in unsafe for token, _, _ in _tokens(data)):
            return None
        # a comment runs to the end of its line
        separator = b"" if not data or data[-1] in b"\r\n" else b"\n"
        return data + separator + b"/Tx BMC\nEMC\n"
    start, end = section
    closing = b"" if end < len(data) else b"EMC\n"
    return data[:start] + b"\n" + data[end:] + closing
