"""
A digital ID and its password, which sign a signature field.

`DigitalSignature` holds what the caller gives until a field is signed. It
keeps them out of its representation and can't be pickled, so they don't end
up in logs or files.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from os import PathLike
from typing import Any, NoReturn

from ..backends.signing import DigitalId, load_digital_id
from ..core.errors import (
    InvalidInputError,
    InvalidInputTypeError,
    InvalidInputValueError,
    quote_key,
    translating,
)
from ..core.inputs import Readable, get_position, read_bytes, readable, set_position
from ..core.rules.properties import BinarySource, type_name

# what a DigitalSignature records before `load` reads its source in a
# `rewinding` block, and what its source becomes when a failed block read a
# file object that can't be moved back
_UNREAD = object()
_CONSUMED = object()


class DigitalSignature:
    """
    A digital ID in a PKCS#12 file, such as a `.p12` or `.pfx` file, and its
    password, to sign a signature field with.

    The ID is read when the field is signed, from the current position of a
    file object. If the fill then fails, a file object is moved back, and one
    that can't be, such as a pipe, can't be read again, so filling with the
    object raises until it is given the ID again. A text password is encoded
    as UTF-8, and bytes are used as they are. The object keeps the source and
    the password only as long as the caller keeps the object. Its
    representation doesn't show them, it can't be pickled, and copying it
    gives the same object, so they aren't copied.
    """

    __slots__ = ("_password", "_position", "_source")

    def __init__(
        self,
        source: bytes | str | PathLike | Readable[bytes],
        *,
        password: str | bytes | None = None,
    ) -> None:
        """
        Holds a digital ID and its password.

        Args:
            source (bytes | str | PathLike | Readable[bytes]): The PKCS#12
                data, a path to a file with it, or an object with a `read`
                method that gives it, such as a file opened in binary mode.
            password (str | bytes | None): The password, or None for an ID
                without one. Defaults to None.

        Raises:
            InvalidInputError: If the source isn't bytes, a path or a readable
                object, or the password isn't text, bytes or None, which is
                also a `TypeError`, or a text password can't be encoded as
                UTF-8, which is also a `ValueError`.
        """
        super().__init__()
        self._source = BinarySource().check(
            source, "DigitalSignature argument 'source'"
        )
        self._password = _encode_password(password)
        self._position = _UNREAD

    def __repr__(self) -> str:
        """
        Represents the object without its source or password.

        Returns:
            str: `DigitalSignature(<redacted>)`.
        """
        return "DigitalSignature(<redacted>)"

    def __reduce_ex__(self, protocol: Any) -> NoReturn:
        """
        Refuses to pickle the object, which would save the ID and its password.

        Args:
            protocol (Any): The pickle protocol.

        Raises:
            InvalidInputError: Always. It is also a `TypeError`, as Python
                raises for an object that can't be pickled.
        """
        msg = "A DigitalSignature can't be pickled, since it holds a digital ID and its password."
        raise InvalidInputTypeError(msg)

    def __copy__(self) -> "DigitalSignature":
        """
        Gives the object itself, so the ID and its password aren't copied.

        Returns:
            DigitalSignature: The object.
        """
        return self

    def __deepcopy__(self, memo: dict) -> "DigitalSignature":
        """
        Gives the object itself, so the ID and its password aren't copied.

        Args:
            memo (dict): The objects that the deep copy has copied.

        Returns:
            DigitalSignature: The object.
        """
        return self

    def load(self, key: str) -> DigitalId:
        """
        Reads the digital ID and loads it to sign a signature field.

        Use the result in a `with` statement, which forgets the private key
        when it ends. A readable source is read from its current position,
        which a `rewinding` block records.

        Args:
            key (str): The key of the signature field, for errors.

        Returns:
            DigitalId: The digital ID.

        Raises:
            InvalidInputError: If the source can't be read, such as a path
                that doesn't exist, which is also the `OSError` that reading
                it raised and has it as its cause, a path can't name a file,
                such as one with a null character, which is also the
                `ValueError` that opening it raised and has it as its cause,
                a readable object gives something other than bytes, which is
                also a `TypeError`, a failed `rewinding` block read a file
                object that can't be moved back, which is also a
                `ValueError`, or the ID can't be loaded or can't sign, as
                `load_digital_id` describes.
        """
        subject = f"Signature field {quote_key(key)}"
        if self._source is _CONSUMED:
            msg = (
                f"{subject}: the digital ID was read from a file object that "
                "can't be moved back, by a fill that failed. Give the ID again "
                "in a new DigitalSignature."
            )
            raise InvalidInputValueError(msg)
        if readable(self._source):
            self._position = get_position(self._source)
        with translating(InvalidInputError, subject):
            data = read_bytes(self._source, f"{subject}: the digital ID")

        return load_digital_id(
            data, self._password, f"digital ID for signature field {quote_key(key)}"
        )

    @contextmanager
    def rewinding(self) -> Iterator[None]:
        """
        Moves a file object that `load` reads in the block back if the block raises.

        A file object that can't be moved back, such as a pipe, can't be read
        again, so `load` raises from then on. The bytes it gave aren't kept,
        since they hold the private key.

        Yields:
            None: Control returns to the block.
        """
        self._position = _UNREAD
        try:
            yield
        except BaseException:
            position = self._position
            if position is not _UNREAD and not set_position(self._source, position):
                self._source = _CONSUMED
            raise
        finally:
            self._position = _UNREAD


def _encode_password(password: Any) -> bytes | None:
    """
    Encodes a digital ID's password as the bytes that unlock the ID.

    The error for a password that can't be encoded has no cause or context,
    since the encoding error holds the password.

    Args:
        password (Any): The password: text, bytes or None.

    Returns:
        bytes | None: The password as bytes, or None for no password.

    Raises:
        InvalidInputError: If the password isn't text, bytes or None, which is
            also a `TypeError`, or the text can't be encoded as UTF-8, such as
            a lone surrogate, which is also a `ValueError`.
    """
    if password is None or isinstance(password, bytes):
        return password
    if not isinstance(password, str):
        msg = (
            "DigitalSignature argument 'password' must be text, bytes or None, "
            f"not {type_name(password)}."
        )
        raise InvalidInputTypeError(msg)

    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError:
        encoded = None
    # raised outside the except clause, so the encoding error isn't its context
    if encoded is None:
        msg = "DigitalSignature argument 'password' can't be encoded as UTF-8."
        raise InvalidInputValueError(msg)

    return encoded
