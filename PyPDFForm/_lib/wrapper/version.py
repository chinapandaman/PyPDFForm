"""
Read and change the PDF version of a `PdfWrapper`, as the Change PDF version
section of the Other utilities page describes.
"""

from __future__ import annotations

from typing import Self

from ..core.constants import PDF_VERSIONS
from ..core.rules.properties import OneOf
from ..pdf.versions import (
    can_need_newer_version,
    get_required_version,
    get_version,
    set_version,
)
from .core import WrapperCore


class VersionMethods(WrapperCore):
    """The property of the PDF version, and the method that changes it."""

    @property
    def version(self) -> str | None:
        """
        Returns the PDF version of the underlying PDF document.

        This is the version in the header of `read()` output. It is read from the
        template's header when the wrapper is created, or set by `change_version`,
        and raised when an operation adds a feature that requires a newer version,
        such as a form field added to a PDF 1.1 document. A header that already
        understates the template's own content is kept. When the template has no
        supported header, the version is read from the current PDF stream instead.
        Pending widget changes are not applied to the wrapper, but those that can
        change the version, such as comb, tooltips, and widget JavaScript, are
        applied to a copy of the PDF, so the result matches the next `read()`.
        When they can't be applied, the committed document's version is returned,
        and `read()` raises the error. For a signed PDF, it is the version in the
        header of the bytes it was opened with, which `read()` returns.

        Returns:
            str | None: The PDF version as a string, or None if the version cannot be determined.
        """

        if self._signed_pdf is not None:
            return get_version(self._signed_pdf)
        version = self._recorded_version()
        if not can_need_newer_version(version):
            return version

        return self._choose_version(
            self._egress(self._with_pending_feature_changes(self._stream)), version
        )

    def change_version(self, version: str) -> Self:
        """
        Changes the PDF version of the underlying document.

        The method replaces the PDF header version marker of the current stream, which
        an earlier operation's PDF writer may have set to its own default, and updates
        the version that `read()` writes into its output. The version is kept for the
        content the document has now, including what `read()` adds for the wrapper's
        current options, such as an AcroForm for `need_appearances`, even if that
        content requires a newer version. Later operations, and options enabled
        later, that add a newer feature raise it again. It does not
        otherwise validate or rewrite the document for version-specific compatibility.

        Args:
            version (str): The new PDF version string (e.g., "1.7"), one of 1.0 to 1.7 and 2.0.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If the version isn't a string, which is also a `TypeError`, or isn't
                one of those versions, such as "9.9", which is also a `ValueError`.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot change the version")
        OneOf(*PDF_VERSIONS).check(version, "change_version argument 'version'")
        with self._restore_on_failure():
            current_stream = self._stream
            updated_stream = set_version(
                current_stream, get_version(current_stream), version
            )
            if (
                updated_stream != current_stream
                or get_version(updated_stream) == version
            ):
                self._stream = updated_stream
                self._version = version
                self._baseline_version = (
                    get_required_version(self._egress(updated_stream))
                    if can_need_newer_version(version)
                    else None
                )

        return self
