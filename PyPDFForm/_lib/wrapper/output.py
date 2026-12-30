"""Read and write the PDF of a `PdfWrapper`, as the Basic Usage page describes."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from os import PathLike
from typing import TYPE_CHECKING, BinaryIO, Self

from ..core.errors import (
    InvalidInputTypeError,
    OutputError,
    OutputOSError,
    signed_pdf_error,
    translating,
)
from ..operations.output import write_path
from .core import WrapperCore

if TYPE_CHECKING:
    from collections.abc import Iterator

_PENDING_WRITE: ContextVar[tuple[WrapperCore, ExitStack] | None] = ContextVar(
    "_PENDING_WRITE", default=None
)


class OutputMethods(WrapperCore):
    """The methods that read and write a wrapper's PDF."""

    def read(self) -> bytes:
        """
        Reads the PDF document and returns its content as bytes.

        This method retrieves the PDF stream and performs several processing steps:
        1. Stages widget hooks and font changes. If a
           hook raises, all queued widget updates are reverted before the error
           propagates. If output fails later, the changes stay queued for retry.
        2. If `need_appearances` is enabled, it handles appearance streams and the
           `/NeedAppearances` flag, which may include removing XFA and explicitly
           generating appearance streams. Fonts registered while it was disabled
           first get the font metrics that appearance generation uses, and
           appearance streams are generated after step 3, since the generator
           draws only the fields that the AcroForm lists.
        3. Adds the fields of page widget annotations to the AcroForm `/Fields`
           array, keeping every field already listed, including fields without
           a widget on a page, and makes page widget appearances valid, such as
           by removing the value strings earlier versions wrote. The stream is
           left unchanged when no page has a widget annotation, unless it is
           encrypted in this step.
           An encrypted template that nothing changed, such as one without
           fields, is returned with its original bytes instead, since a
           signature can cover them.
        4. Encrypts the output the way the template was encrypted, in the same
           write as step 3, as `use_encryption` describes. It keeps the
           template's cipher, owner password, and permissions, such as not
           allowing printing. A merged PDF is encrypted the way its first
           encrypted input was. With AES, the bytes of the output differ from
           one read to the next, but its content doesn't.
        5. Writes the wrapper's PDF version into the header after egress
           processing, since PDF writers may emit their own default version.
           The version read from the template or set by `change_version` is
           raised when the output has a newer feature than both it and the
           content it was read or set for, such as an interactive form added to
           a PDF 1.1 document.
        The wrapper's stored stream is not replaced by these final egress-only changes.

        A signed PDF, as the constructor finds it, is returned with the bytes it was
        opened with instead, without any of these steps, whatever the options, such as
        `need_appearances`, since its signatures cover those bytes.

        Returns:
            bytes: The processed PDF document content as a byte string.

        Raises:
            PyPDFFormError: If a queued change can't be applied, such as a font
                that isn't registered (`InvalidInputError`), a field without a
                default appearance (`UnsupportedFeatureError`), or a property
                that a parent field shared with other fields sets
                (`InvalidOperationError`). The error names the field and is
                also a `ValueError`.
        """

        pending = _PENDING_WRITE.get()
        if pending is not None and pending[0] is self:
            return pending[1].enter_context(self._staged_output())
        with self._staged_output() as content:
            return content

    @contextmanager
    def _read_for_write(self) -> Iterator[bytes]:
        """
        Calls the public read method, including any subclass override.

        Keep this wrapper's staged output open until the destination accepts
        the bytes. Restore the previous context before calling the destination
        so reads it initiates are independent of this write.
        """
        with ExitStack() as stack:
            token = _PENDING_WRITE.set((self, stack))
            try:
                content = self.read()
            finally:
                _PENDING_WRITE.reset(token)
            yield content

    def write(self, dest: str | bytes | PathLike | BinaryIO) -> Self:
        """
        Call `read()`, then write its result to a path or an open binary stream.

        Paths use atomic replacement after a sibling temporary file closes; failures preserve
        existing bytes. Symlinks are followed and permission bits preserved; new files are
        private (0600 on POSIX). Other metadata and hard links are not preserved. Stream write
        failures can leave partial output. Streams may return None when they do not report a
        byte count.
        If output fails after applying the hooks, the edits stay queued for retry.
        For a signed PDF, `read()` must return the bytes it was opened with, so a
        subclass that changes them can't write them.

        Args:
            dest (str | bytes | PathLike | BinaryIO): A regular file path or writable binary stream.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If `dest` is neither a path nor an object with a `write` method. It
                is also a `TypeError`.
            PyPDFFormError: If a queued change can't be applied, as `read()` describes.
            InvalidOperationError: If the PDF is signed and `read()` returned other bytes.
                Nothing is written. It is also a `ValueError`.
            OutputError: If the path isn't a regular file, the temporary file or stream was written
                incompletely, or writing raised an `OSError`, such as `PermissionError`. It is also
                an `OSError`, the one writing raised, which is its cause. If the path can't name a
                file, such as one with a null character, it is also the `ValueError` that writing
                raised, which is its cause. Nothing is written.
        """

        is_path = isinstance(dest, (str, bytes, PathLike))
        if not is_path and not callable(getattr(dest, "write", None)):
            msg = (
                "write argument 'dest' must be a file path or a writable binary "
                f"stream, not {type(dest).__name__}."
            )
            raise InvalidInputTypeError(msg)

        with (
            self._read_for_write() as content,
            translating(OutputError, "Cannot write the PDF"),
        ):
            if self._signed_pdf is not None and content != self._signed_pdf:
                action = "Cannot write bytes from read() that differ from the PDF's"
                raise signed_pdf_error(action)
            if is_path:
                write_path(dest, content)
            else:
                written = dest.write(content)
                if written is not None and written != len(content):
                    message = "The PDF stream write was incomplete."
                    raise OutputOSError(message)

        return self
