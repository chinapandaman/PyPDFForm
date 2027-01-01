"""
Write a PDF once, with a signature of the bytes that it writes.

A signature dictionary's `/ByteRange` gives the bytes that its signature
covers: the whole PDF but the dictionary's own `/Contents` string, which
holds the signature. `add_signature` adds a signature dictionary whose
`/ByteRange` and `/Contents` are placeholders of a fixed length. They record
where the writer writes them, so no text of the PDF is searched for.
`write_signed` writes the PDF, or only a revision that it appends to an
earlier one, fills in the `/ByteRange`, has the bytes it covers signed and
puts the signature into the `/Contents` string, followed by zeros. Nothing
else of the PDF changes after it is signed.
"""

from collections.abc import Callable, Mapping
from typing import Any, cast

from pypdf import PdfWriter
from pypdf.generic import (
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    PdfObject,
)

from ...core.errors import OutputOSError
from ...core.pdf_names import ByteRange, Contents
from .adapter import add_object, write_increment, write_pdf

# the digits of the last three numbers of a /ByteRange, as many as a PDF of
# up to 9.3 GiB needs
_DIGITS = 10


class _Placeholder(NullObject):
    """
    Bytes that a PDF writer writes as they are, recording where it writes them.

    It is a null object to pypdf, which copies and compares it as one, so a
    copy writes `null` and records nothing.

    Attributes:
        data (bytes): The bytes.
        positions (list[int]): Where the writer wrote them, in order.
    """

    def __init__(self, data: bytes) -> None:
        """
        Holds the bytes to write.

        Args:
            data (bytes): The bytes.
        """
        super().__init__()
        self.data = data
        self.positions: list[int] = []

    def write_to_stream(self, stream: Any, *_args: object) -> None:
        """
        Writes the bytes and records where.

        pypdf before version 7 also gives a key to encrypt with, which is
        None for a PDF without encryption.

        Args:
            stream (Any): The stream the PDF is written to.
            *_args (object): What else the writer gives.
        """
        self.positions.append(stream.tell())
        stream.write(self.data)


def add_signature(
    writer: PdfWriter, entries: Mapping[str, PdfObject]
) -> IndirectObject:
    """
    Adds a signature dictionary to a writer, for `write_signed` to fill in.

    Its entries, which are direct, are those given, followed by a
    `/ByteRange` and a `/Contents` string. The writer must not encrypt the
    PDF.

    Args:
        writer (PdfWriter): The writer.
        entries (Mapping[str, PdfObject]): The other entries, such as
            `/Type` and `/SubFilter`.

    Returns:
        IndirectObject: The writer-owned reference to the dictionary.
    """
    dictionary = DictionaryObject(
        {NameObject(key): value for key, value in entries.items()}
    )
    # "[", the first number, 0, the other three after spaces, and "]"
    length = 3 + 3 * (_DIGITS + 1)
    dictionary[NameObject(ByteRange)] = _Placeholder(
        _get_byte_range([0, 0, 0, 0], length)
    )
    dictionary[NameObject(Contents)] = _Placeholder(b"<>")
    return add_object(writer, dictionary)


def write_signed(
    writer: PdfWriter,
    signature: IndirectObject,
    sign: Callable[[bytes], bytes],
    size: int,
    previous: bytes | None = None,
) -> bytes:
    """
    Writes a PDF once, with a signature of the bytes that it writes.

    The `/Contents` string of the signature dictionary that `add_signature`
    added has room for a signature of `size` bytes. Once the PDF is written,
    its `/ByteRange` gets the first byte, the length up to the string, the
    first byte after the string and the length from there to the end of the
    PDF. `sign` then signs those two spans, one after the other, and the
    signature fills the string, followed by zeros. When the signature is
    larger than `size`, the PDF is written again with room for that size and
    signed again; nothing is cut off. With `previous`, the writer appends a
    revision to it, as `write_increment` describes, so the signature covers
    `previous` too, which stays as it is.

    Args:
        writer (PdfWriter): The writer, which isn't encrypted.
        signature (IndirectObject): The signature dictionary, which
            `add_signature` added to the writer.
        sign (Callable[[bytes], bytes]): Signs data, such as `DigitalId.sign`.
        size (int): The most bytes the signature is expected to take, such as
            `DigitalId.signature_size`.
        previous (bytes | None): The PDF that the writer appends a revision
            to, which `incremental_writer` opened, or None to write the whole
            PDF. Defaults to None.

    Returns:
        bytes: The signed PDF.

    Raises:
        OutputError: If writing the PDF fails, as `write_increment`
            describes with `previous`, the PDF is too large for the numbers
            of its `/ByteRange`, or the signature still doesn't fit when the
            PDF is written again for it. It is also an `OSError`.
    """
    dictionary = cast("DictionaryObject", signature.get_object())
    byte_range = cast("_Placeholder", dictionary[ByteRange])
    contents = cast("_Placeholder", dictionary[Contents])
    for _ in range(2):
        contents.data = b"<" + b"00" * size + b">"
        byte_range.positions.clear()
        contents.positions.clear()
        data = bytearray(
            write_pdf(writer) if previous is None else write_increment(writer, previous)
        )
        start = _get_position(contents, data)
        end = start + len(contents.data)
        at = _get_position(byte_range, data)
        data[at : at + len(byte_range.data)] = _get_byte_range(
            [0, start, end, len(data) - end], len(byte_range.data)
        )
        signed = sign(bytes(data[:start] + data[end:]))
        if len(signed) <= size:
            data[start + 1 : end - 1] = (
                signed.hex().encode("ascii").ljust(2 * size, b"0")
            )
            return bytes(data)
        size = len(signed)

    msg = "Cannot sign the PDF: the signature doesn't fit the room reserved for it."
    raise OutputOSError(msg)


def _get_position(placeholder: _Placeholder, data: bytearray) -> int:
    """
    Gives where the writer wrote a placeholder, which it must write once.

    Args:
        placeholder (_Placeholder): The placeholder.
        data (bytearray): The PDF that the writer wrote.

    Returns:
        int: The position of its first byte.

    Raises:
        OutputError: If the writer didn't write it once, as it is. It is also
            an `OSError`.
    """
    positions = placeholder.positions
    if len(positions) != 1 or (
        data[positions[0] : positions[0] + len(placeholder.data)] != placeholder.data
    ):
        msg = "Cannot sign the PDF: the signature dictionary wasn't written once."
        raise OutputOSError(msg)
    return positions[0]


def _get_byte_range(numbers: list[int], length: int) -> bytes:
    """
    Writes a `/ByteRange` array, padded with spaces before its `]`.

    Args:
        numbers (list[int]): Its four numbers.
        length (int): How many bytes it takes.

    Returns:
        bytes: The array.

    Raises:
        OutputError: If the numbers don't fit, since they have more digits
            than `_DIGITS`. It is also an `OSError`.
    """
    text = " ".join(str(each) for each in numbers).encode("ascii")
    if len(text) > length - 2:
        msg = "Cannot sign the PDF: it is too large for the numbers of its /ByteRange."
        raise OutputOSError(msg)
    return b"[" + text.ljust(length - 2) + b"]"
