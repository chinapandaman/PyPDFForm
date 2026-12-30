"""
Module for adapting different types of input to a consistent byte stream.

This module provides utility functions to adapt various types of input,
such as file paths, file-like objects, and byte streams, into a consistent
byte stream format. This is particularly useful when dealing with PDF form
filling operations, where the input PDF template can be provided in different
forms. The module ensures that the input is properly converted into a byte
stream before further processing.
"""

from io import BufferedReader
from os import PathLike, fspath
from os.path import isfile
from typing import Any, Protocol, TypeGuard, TypeVar, cast

from .errors import InvalidInputTypeError, UnusablePathError

_Contents_co = TypeVar("_Contents_co", covariant=True)


class Readable(Protocol[_Contents_co]):
    """A source such as a file or BlankPage, read without a size argument."""

    def read(self) -> _Contents_co:
        """Return the source contents."""
        ...


def readable(obj: object) -> TypeGuard[Readable[object]]:
    """
    Check if an object has a readable "read" attribute.

    This function determines whether the provided object has a "read" attribute that is callable.
    It is used to identify file-like objects or streams that can be read from.

    Args:
        obj (object): The object to check for a readable "read" attribute.

    Returns:
        bool: True if the object has a callable "read" attribute, indicating it is readable.
              Returns False otherwise.
    """
    return callable(getattr(obj, "read", None))


def get_position(source: Any) -> Any:
    """
    Gets the position of a readable object.

    Args:
        source (Any): The object, which a caller can define, so finding its
            position can raise any error.

    Returns:
        Any: The position, or None when the object doesn't give one.
    """
    try:
        return source.tell()
    except Exception:  # noqa: BLE001 # pylint: disable=W0718
        return None


def set_position(source: Any, position: Any) -> bool:
    """
    Moves a readable object to a position.

    Args:
        source (Any): The object, which a caller can define, so moving it can
            raise any error.
        position (Any): The position, as `get_position` gives it.

    Returns:
        bool: Whether the object was moved.
    """
    if position is None:
        return False
    try:
        source.seek(position)
    except Exception:  # noqa: BLE001 # pylint: disable=W0718
        return False

    return True


def _open_path(path: str | bytes) -> BufferedReader:
    """
    Opens a file to read its bytes.

    Args:
        path (str | bytes): The path, as `os.fspath` gives it.

    Returns:
        BufferedReader: The open file.

    Raises:
        OSError: If the file cannot be opened, such as ``FileNotFoundError``
            for a missing path.
        UnusablePathError: If the path can't name a file, such as one with a
            null character, as `UnusablePathError` describes. It is also a
            `ValueError`.
    """
    try:
        return open(path, "rb")
    except ValueError as error:
        raise UnusablePathError(str(error)) from error


def fp_or_f_obj_or_stream_to_stream(
    fp_or_f_obj_or_stream: bytes | str | PathLike | Readable[bytes],
) -> bytes:
    """
    Adapt a file path, file object, or stream to a byte stream.

    This function takes a file path, a file object, or a byte stream and adapts it to a
    consistent byte stream.
    It handles different input types, including:
        - byte streams (bytes)
        - file paths (str or PathLike)
        - file-like objects with a read() method (Readable)
    Paths are opened directly, so a missing path raises ``FileNotFoundError``.
    A path-like object gives its path with `os.fspath` first, so an error its
    `__fspath__` raises is left as it is. Empty bytes and empty readable
    objects are returned as ``b""``.

    Args:
        fp_or_f_obj_or_stream (bytes | str | PathLike | Readable[bytes]): The input to adapt.
            It can be a byte stream, a file path, or a file object.

    Returns:
        bytes: The byte stream representation of the input.

    Raises:
        OSError: If a file path cannot be opened, such as ``FileNotFoundError``
            for a missing path.
        UnusablePathError: If a file path can't name a file, such as one with
            a null character, as `UnusablePathError` describes. It is also a
            `ValueError`.
        InvalidInputError: If the input is not bytes, a file path, or a
            readable object. It is also a `TypeError`.
    """
    # not cached to handle writing to the same disk file
    if isinstance(fp_or_f_obj_or_stream, bytes):
        result = fp_or_f_obj_or_stream

    elif readable(fp_or_f_obj_or_stream):
        result = cast("Readable[bytes]", fp_or_f_obj_or_stream).read()

    elif isinstance(fp_or_f_obj_or_stream, (str, PathLike)):
        with _open_path(fspath(fp_or_f_obj_or_stream)) as _file:
            result = _file.read()

    else:
        msg = (
            "Expected bytes, a file path, or a readable binary stream, "
            f"got {type(fp_or_f_obj_or_stream).__name__}."
        )
        raise InvalidInputTypeError(msg)
    return result


def read_bytes(source: Any, what: str) -> bytes:
    """
    Reads binary data from bytes, a file path or a readable object.

    The source is read as `fp_or_f_obj_or_stream_to_stream` reads it. A
    readable object must give bytes, such as a file opened in binary mode.

    Args:
        source (Any): The source, which the caller gives.
        what (str): What the source is, for errors, such as
            `PdfWrapper argument 'template'`.

    Returns:
        bytes: The data.

    Raises:
        OSError: If a file path cannot be opened, such as
            ``FileNotFoundError`` for a missing path.
        UnusablePathError: If a file path can't name a file, such as one with
            a null character. It is also a `ValueError`.
        InvalidInputError: If the source is not bytes, a file path, or a
            readable object, or a readable object gives something other than
            bytes, such as text or None. It is also a `TypeError`.
    """
    # a readable object the caller defines can give anything
    data = cast("object", fp_or_f_obj_or_stream_to_stream(source))
    if not isinstance(data, bytes):
        msg = f"{what} must give bytes when read, not {type(data).__name__}."
        raise InvalidInputTypeError(msg)

    return data


def fp_or_f_obj_or_f_content_to_content(
    fp_or_f_obj_or_f_content: str | Readable[object],
) -> str:
    """
    Adapt a file path, file object, or file content to file content.

    This function takes a file path, a file object, or file content and adapts it to a
    consistent string.
    It handles different input types, including:
        - file content (str)
        - file paths (str)
        - file-like objects with a read() method (Readable)
    Existing string paths are opened as UTF-8 text. Other strings are returned
    unchanged, so callers can pass literal script or text content directly.
    Readable objects are read and converted with ``str(...)``.

    Args:
        fp_or_f_obj_or_f_content (str | Readable[object]): The input to adapt.
            It can be file content, a file path (string), or a file object.

    Returns:
        str: The file content representation of the input.
    """
    result = ""
    if readable(fp_or_f_obj_or_f_content):
        result = str(fp_or_f_obj_or_f_content.read())

    elif isinstance(fp_or_f_obj_or_f_content, str):
        if isfile(fp_or_f_obj_or_f_content):
            with open(fp_or_f_obj_or_f_content, encoding="utf-8") as _file:
                result = _file.read()
        else:
            result = fp_or_f_obj_or_f_content

    return result
