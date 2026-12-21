# -*- coding: utf-8 -*-
"""Manage temporary names in ReportLab's process-wide font registry."""

from contextlib import contextmanager
from io import BytesIO
from typing import Generator, Mapping, NamedTuple, Optional
from uuid import uuid4

from reportlab.pdfbase.pdfmetrics import (
    _fonts,  # pyright: ignore[reportAttributeAccessIssue]  # Private registry omitted by the stubs.
    getFont,
    getTypeFace,
    standardFonts,
    stringWidth,
)
from reportlab.pdfbase.ttfonts import TTFError, TTFont

from .cache import cached

# the PostScript names of the standard 14 fonts
STANDARD_FONTS = frozenset(standardFonts)


class GlyphMetrics(NamedTuple):
    """
    The metrics of a standard 14 font, in thousandths of its size.

    Attributes:
        widths (Mapping[str, float]): The width of each glyph, by its name.
        ascent (float): How far its glyphs reach above the baseline.
        descent (float): How far they reach below it, as a negative number.
    """

    widths: Mapping[str, float]
    ascent: float
    descent: float


def check_font_name(name: str) -> None:
    """Raise KeyError if ReportLab cannot resolve a drawing font."""
    getFont(name)


def get_standard_metrics(font: str) -> Optional[GlyphMetrics]:
    """
    Gets the metrics ReportLab has for a standard 14 font.

    Args:
        font (str): The font's PostScript name, such as `Helvetica`.

    Returns:
        Optional[GlyphMetrics]: Its metrics, or None when it isn't one of the
            standard 14 fonts.
    """
    if font not in STANDARD_FONTS:
        return None
    face = getTypeFace(font)
    return GlyphMetrics(face.glyphWidths, face.ascent, face.descent)


@contextmanager
def temporary_font_registration(
    fonts: list[tuple[str, bytes]],
) -> Generator[dict[str, str], None, None]:
    """
    Registers a list of fonts temporarily with unique names, yielding a mapping
    from the original font names to the unique names.

    The fonts are inserted into ReportLab's global font registry for the duration
    of the context manager. Every inserted entry is tracked independently of the
    alias mapping and removed on exit, including setup and drawing failures.
    Repeated aliases resolve to the last registration. Cleanup only removes
    entries still referencing the font objects inserted by this context.

    Sequential and nested contexts are supported. Callers must serialize threaded
    PyPDFForm and direct ReportLab operations in the same process for the entire
    operation; this context manager does not synchronize the global registry.

    Args:
        fonts (list[tuple[str, bytes]]): A list of tuples, each containing a font name and its
            TTF stream.

    Yields:
        dict: A mapping of the original font names to the temporary unique names used by ReportLab.
    """
    font_mapping = {}
    registered_fonts = {}
    try:
        for font_name, ttf_stream in fonts:
            rl_name = uuid4().hex
            while rl_name in _fonts:
                rl_name = uuid4().hex
            font = TTFont(rl_name, BytesIO(ttf_stream))
            registered_fonts[rl_name] = font
            _fonts[rl_name] = font
            font_mapping[font_name] = rl_name

        yield font_mapping
    finally:
        for rl_name, font in registered_fonts.items():
            if _fonts.get(rl_name) is font:
                del _fonts[rl_name]


def text_width(value: str, font: str, size: float) -> float:
    """Measure grid labels in the same units as the drawing canvas."""
    return stringWidth(value, font, size)


@cached
def validate_font(font_name: str, ttf_stream: bytes) -> bool:
    """
    Validates a TrueType font stream.

    This checks if the provided stream is a valid TrueType font by parsing it
    with ReportLab's TTFont.

    Args:
        font_name (str): The name of the font.
        ttf_stream (bytes): The font file data in TTF format. This should be the raw
            bytes of the TTF file.

    Returns:
        bool: True if the font stream is valid, False otherwise.
            Returns False if a TTFError occurs during parsing, which usually
            indicates an invalid TTF stream.
    """
    try:
        TTFont(name=font_name, filename=BytesIO(ttf_stream))
    except TTFError:
        return False
    return True


@cached
def get_base_font_name(ttf_stream: bytes) -> str:
    """
    Extracts the base font name from a TrueType font stream.

    This function parses the TTF stream with ReportLab to extract the font's face
    name, prefixes it with ``/`` for use as a PDF name, and caches the result.

    Args:
        ttf_stream (bytes): The font file data in TTF format.

    Returns:
        str: The base font name, prefixed with a forward slash.
    """
    return f"/{TTFont(name='new_font', filename=BytesIO(ttf_stream)).face.name.ustr}"
