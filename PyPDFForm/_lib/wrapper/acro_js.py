"""
Read and set the JavaScript that a PDF runs when it opens, as the Execute
JavaScript on PDF open section of the Embed PDF JavaScript page describes.
"""

from __future__ import annotations

from typing import TextIO

from ..core.errors import InvalidInputError, translating
from ..core.inputs import fp_or_f_obj_or_f_content_to_content
from ..core.rules.properties import Script
from ..operations.acro_js import get_on_open_javascript, set_on_open_javascript
from .core import WrapperCore


class AcroJsMethods(WrapperCore):
    """The property of the JavaScript that the PDF runs when it opens."""

    @property
    def on_open_javascript(self) -> str | None:
        """
        Gets the JavaScript stored in the PDF's document-open action.

        The script is read lazily from the current PDF stream, including an existing
        JavaScript `/OpenAction` in the input template.

        Returns:
            str | None: The document-open script, or None if absent or unreadable.
        """

        with self._staged_read() as source:
            return get_on_open_javascript(source._stream)  # noqa: SLF001 # pylint: disable=W0212

    @on_open_javascript.setter
    def on_open_javascript(self, value: str | TextIO) -> None:
        """
        Sets the JavaScript script that executes when the PDF is opened.

        Assignment immediately writes a JavaScript `/OpenAction` to the stored
        PDF stream, replacing any existing document-open action.

        Args:
            value (str | TextIO): The JavaScript script, provided as either:
                - str: The JavaScript code as a string, or a file path to a .js file.
                - TextIO: An open file-like object containing the JavaScript code.

        Raises:
            InvalidInputError: If the value is neither a string nor a readable object,
                such as None, which is also a `TypeError`. If the script file can't be
                read, it is also the `OSError` that reading it raised, which is its cause.
            InvalidOperationError: If the PDF is signed, whatever the value.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot set the document-open JavaScript")
        subject = "PdfWrapper property 'on_open_javascript'"
        Script().check(value, subject)
        with translating(InvalidInputError, subject):
            script = fp_or_f_obj_or_f_content_to_content(value)
        with self._restore_on_failure():
            self._stream = set_on_open_javascript(self._stream, script)
