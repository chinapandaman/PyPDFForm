"""
Draw text, images and shapes on the pages of a `PdfWrapper`, as the Draw
elements page describes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from ..backends.reportlab.fonts import temporary_font_registration
from ..core.rules.arguments import check_placements
from ..model.raw import RawText, RawTypes
from ..operations.draw import create_watermarks_and_draw, merge_watermarks_with_pdf
from .core import WrapperCore

if TYPE_CHECKING:
    from collections.abc import Sequence


class DrawMethods(WrapperCore):
    """The method that draws on pages."""

    def draw(self, elements: Sequence[RawTypes]) -> Self:
        """
        Draws raw elements (text, images, etc.) directly onto the PDF pages.

        This method is the primary mechanism for drawing non-form field content.
        It takes a list of raw element objects, temporarily registers the latest
        custom font of each name for ReportLab drawing, renders the elements onto
        page watermarks, and merges those watermarks into the page content.
        Annotations, including widgets, keep their objects, so references to
        them, such as the AcroForm field tree, are unchanged. Registered fonts
        stay in the AcroForm resources and are not embedded again.

        Every argument of every element, including its page, the font of text,
        and the data of an image, is checked before anything is drawn, so an
        element that can't be drawn draws none. If drawing still fails, such as
        for image data that isn't an image, the PDF and the widgets' pending
        changes are restored before the error is raised.

        Args:
            elements (Sequence[RawTypes]): A list of raw elements to draw (e.g., [RawText(...),
                RawImage(...)]).

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If an item isn't a raw element, an argument is of
                the wrong type or out of range, a page isn't a page of the PDF,
                the font of text is neither a registered font nor a standard
                PDF font, reading an image doesn't give bytes, or an image path
                can't name a file, such as one with a null character. The error
                names the element by its position and is also a `TypeError`
                for a value of the wrong type and a `ValueError` otherwise.
            OSError: If an image path can't be opened, such as
                `FileNotFoundError`.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot draw on the pages")
        elements = check_placements(
            elements,
            RawTypes,
            "draw argument 'elements'",
            "a raw element, such as RawElements.RawText",
            self._page_count,
        )
        with self._restore_on_failure():
            # Only the latest registration of a name can be drawn.
            with temporary_font_registration(
                list(dict(self._font_register_events).items())
            ) as font_mapping:
                for i, each in enumerate(elements):
                    if isinstance(each, RawText):
                        each.check_font(i, font_mapping)
                watermarks = create_watermarks_and_draw(
                    self._stream, [each.to_draw for each in elements], font_mapping
                )

            self._stream = merge_watermarks_with_pdf(self._stream, watermarks)

        return self
