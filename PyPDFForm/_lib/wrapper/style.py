"""
Read and change the title of a `PdfWrapper`, as the Change PDF title section of
the Modify PDF & form fields page describes.
"""

from __future__ import annotations

from ..operations.style.title import get_title, set_title
from .core import WrapperCore


class StyleMethods(WrapperCore):
    """The property of the PDF's title."""

    @property
    def title(self) -> str | None:
        """
        Gets the title stored in the PDF's document metadata.

        The title is read lazily from the current PDF stream.

        Returns:
            str | None: The current document title, or None when no title exists.
        """

        with self._staged_read() as source:
            return get_title(source._stream)  # noqa: SLF001 # pylint: disable=W0212

    @title.setter
    def title(self, value: str | None) -> None:
        """
        Updates the title stored in the PDF's document metadata.

        A non-None value is written to the underlying PDF stream immediately.
        None is ignored so the current title is preserved.

        Args:
            value (str | None): The new document title, or None to preserve the
                current title.

        Raises:
            InvalidInputError: If the title isn't a string or None. It is also
                a `TypeError`.
            InvalidOperationError: If the PDF is signed, whatever the value.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot set the title")
        if value is not None:
            self.USER_PARAM_RULES["title"].check(value, "PdfWrapper option 'title'")
            with self._restore_on_failure():
                self._stream = set_title(self._stream, value)
