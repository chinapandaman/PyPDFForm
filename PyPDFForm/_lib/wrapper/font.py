"""
Register fonts on a `PdfWrapper` and list them, as the Register fonts page
describes, and register them again on a wrapper made from another one.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING, BinaryIO, Self

from ..backends.reportlab.fonts import validate_font
from ..core.errors import InvalidInputError, translating
from ..core.inputs import read_bytes
from ..core.rules.properties import BinarySource, String
from ..operations.font import register_font_acroform
from .core import WrapperCore

if TYPE_CHECKING:
    from os import PathLike


class FontMethods(WrapperCore):
    """The methods that register fonts and list them."""

    @staticmethod
    def _register_fonts(
        other: FontMethods,
        font_resources: dict[tuple[str, bytes], str],
        font_register_events: list[tuple[str, bytes]],
        fonts_without_metrics: dict[str, bytes],
    ) -> None:
        """
        Registers custom fonts on a wrapper created from another one.

        The new wrapper's PDF already has the fonts under the same resource
        names, so they are registered without embedding them again. The fonts
        are passed in, rather than read from the other wrapper, so a page can
        be built after the wrapper it comes from has changed.

        Args:
            other (PdfWrapper): The new wrapper, of a page or a merged PDF.
            font_resources (dict[tuple[str, bytes], str]): The resource name
                of each registered font, by its name and TTF stream.
            font_register_events (list[tuple[str, bytes]]): The name and TTF
                stream of each distinct registration, ordered by when each was
                last registered.
            fonts_without_metrics (dict[str, bytes]): The TTF stream of each
                font of its PDF that still needs metrics in `read()`, by its
                resource name.
        """

        # pylint: disable=W0212
        other._embedded_fonts = font_resources
        for event in font_register_events:
            other.register_font(event[0], event[1])
        other._embedded_fonts = {}
        other._fonts_without_metrics.update(fonts_without_metrics)

    @property
    def fonts(self) -> list:
        """
        Returns a list of the names of the currently registered fonts.

        Accessing this property loads AcroForm fonts from the PDF stream if
        they have not already been loaded.

        Returns:
            list: A list of font names (str).
        """

        return list(self._ensure_available_fonts_loaded().keys())

    def register_font(
        self,
        font_name: str,
        ttf_file: bytes | str | PathLike | BinaryIO,
    ) -> Self:
        """
        Registers a custom font for use in the PDF.

        Valid TrueType font data is embedded into the PDF's AcroForm resources and
        recorded under the user-provided `font_name`. Registering the same name
        and font bytes again reuses the embedded resource and the bytes kept from
        the first registration. The registration input is kept so the font can be
        used for drawing and registered again on wrappers created from this one,
        such as pages and merged PDFs, which use the font they
        already have rather than embedding it again. A font registered while
        `need_appearances` is disabled gets the font metrics that appearance generation
        uses in `read()` output once it is enabled. Invalid font streams are ignored,
        but a missing font path raises, and so does a readable object that gives
        something other than bytes.

        Args:
            font_name (str): The name of the font. This name will be used to reference the font
                when drawing text.
            ttf_file (bytes | str | PathLike | BinaryIO): The TTF file data, provided as either:
                - bytes: The raw TTF file data as a byte string.
                - str | PathLike: The file path to the TTF file.
                - BinaryIO: An open file-like object containing the TTF file data.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If the font name isn't a string, the font input type is
                unsupported, or a readable font input gives something other than bytes, such
                as text or None, which is also a `TypeError`. If the font path cannot be
                opened, it is also the `OSError` that opening it raised, such as
                `FileNotFoundError`, which is its cause. If the path can't name a file, such as
                one with a null character, it is also a `ValueError`, and the error opening it
                raised is its cause.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot register a font")
        String().check(font_name, "register_font argument 'font_name'")
        subject = "register_font argument 'ttf_file'"
        BinarySource().check(ttf_file, subject)
        with translating(InvalidInputError, subject):
            ttf_file = read_bytes(ttf_file, subject)

        if validate_font(font_name, ttf_file):
            registration = (font_name, ttf_file)
            replay_name = self._embedded_fonts.get(registration)
            # Page and merge copies already own the embedded resource.
            # Recording its alias must not flush their queued edits.
            with self._restore_on_failure() if replay_name is None else nullcontext():
                self._ensure_available_fonts_loaded()
                new_font_name = replay_name or self._font_resources.get(registration)
                if new_font_name is None:
                    self._stream, new_font_name = register_font_acroform(
                        self._stream, ttf_file, self.need_appearances
                    )
                    if not self.need_appearances:
                        self._fonts_without_metrics[new_font_name] = ttf_file
                self._available_fonts[font_name] = new_font_name
                events = self._font_register_events
                if registration in self._font_resources:
                    # A repeat keeps the bytes stored first and moves to the
                    # end, where the latest registration selects the font.
                    registration = events.pop(events.index(registration))
                events.append(registration)
                self._font_resources[registration] = new_font_name

        return self
