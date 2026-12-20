# -*- coding: utf-8 -*-
"""
Draws multiline text and text outside WinAnsi in registered fonts.

qpdf, which generates appearance streams for pikepdf, draws a text field's
value on a single line, so PyPDFForm draws a multiline text field's text
itself. The text wraps at the field's width and is aligned as the field's
quadding (`/Q`) says. At an automatic font size (`0 Tf`), it is drawn at the
largest size, up to 12 points, at which every line fits, trying sizes half a
point apart down to 4 points. Text that doesn't fit is clipped to the field.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Optional

from fontTools.agl import UV2AGL
from pikepdf import Array, Dictionary

from .constants import (
    BC,
    BS,
    MK,
    BaseFont,
    FirstChar,
    FontDescriptor,
    MissingWidth,
    Subtype,
    TrueType,
    W,
    Widths,
)
from .content_section import get_state_resets
from .default_appearance import DrawingStyle
from .reportlab_fonts import GlyphMetrics, get_standard_metrics

_MAX_AUTO_SIZE = Decimal(12)
_MIN_AUTO_SIZE = Decimal(4)
_SIZE_STEP = Decimal("0.5")
_LINE_BREAKS = re.compile(r"\r\n|\r|\n")
_THAI_UPPER = "\u0e31\u0e34\u0e35\u0e36\u0e37\u0e47\u0e4d"
_THAI_LOWER = "\u0e38\u0e39"
_THAI_ABOVE = _THAI_UPPER + "\u0e48\u0e49\u0e4a\u0e4b\u0e4c\u0e4e"
# Sara am has an advance but its circle sits on the preceding consonant.
_WRAP_UNIT = re.compile(r".[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]*\u0e33?")
_SIMPLE_FONTS = {"/Type1", "/MMType1", TrueType}
# the space between a border and the clipped area, and between that and the text
_PADDING = Decimal(1)
_ROUNDING = Decimal("0.001")


@dataclass(frozen=True)
class TextFont:
    """
    The codes and metrics of a font used to draw a field.

    Attributes:
        codes (Mapping[str, int]): The code of each character the font can
            show.
        widths (Mapping[str, Decimal]): The width of each of those
            characters, in thousandths of the font size.
        ascent (Decimal): How far its glyphs reach above the baseline, in
            thousandths of the font size.
        descent (Decimal): How far they reach below it, as a negative number.
        composite (bool): Whether character codes occupy two bytes.
    """

    codes: Mapping[str, int]
    widths: Mapping[str, Decimal]
    ascent: Decimal
    descent: Decimal
    composite: bool = False


def read_text_font(font: Dictionary, characters: list[str]) -> Optional[TextFont]:
    """
    Reads the codes and metrics of a simple font.

    Each character is shown with its lowest code. The widths are the font's
    `/Widths`, with its descriptor's `/MissingWidth` for a code they leave
    out, or, for a standard 14 font without them, ReportLab's widths of the
    glyphs Adobe's glyph list names for the characters. The ascent and
    descent are its descriptor's or, for a standard 14 font without them,
    ReportLab's.

    Args:
        font (Dictionary): The font.
        characters (list[str]): The character of each code from 0 to 255,
            empty for a code whose character isn't known.

    Returns:
        Optional[TextFont]: The codes and metrics, without the characters
            that aren't printable or have no width, or the replacement
            character an encoding's undefined code reads as, or None when the
            font isn't a Type 1 or TrueType font, or has neither the widths
            nor the ascent and descent of its glyphs.
    """
    if font.get(Subtype) not in _SIMPLE_FONTS:
        return None
    descriptor = font.get(FontDescriptor)
    descriptor = descriptor if isinstance(descriptor, Dictionary) else Dictionary()
    standard = get_standard_metrics(str(font.get(BaseFont))[1:])
    widths, first = font.get(Widths), font.get(FirstChar)
    if isinstance(widths, Array) and isinstance(first, int):
        missing = descriptor.get(MissingWidth, 0)
        by_code = [
            widths[code - int(first)]
            if 0 <= code - int(first) < len(widths)
            else missing
            for code in range(len(characters))
        ]
    elif standard is not None:
        by_code = [
            standard.widths.get(UV2AGL.get(ord(each), "")) if len(each) == 1 else None
            for each in characters
        ]
    else:
        return None

    codes, measured = {}, {}
    for code, character in enumerate(characters):
        width = _get_number(by_code[code])
        # an encoding's undefined code reads as the replacement character
        if (
            len(character) == 1
            and character.isprintable()
            and character != "�"
            and character not in codes
            and width is not None
        ):
            codes[character], measured[character] = code, width

    return measured_font(codes, measured, descriptor, standard)


def measured_font(
    codes: Mapping[str, int],
    measured: Mapping[str, Decimal],
    descriptor: Dictionary,
    standard: GlyphMetrics | None = None,
    *,
    composite: bool = False,
) -> Optional[TextFont]:
    """Validate vertical metrics before using them to fit text to a field."""
    ascent = _get_number(descriptor.get("/Ascent"))
    descent = _get_number(descriptor.get("/Descent"))
    if (ascent is None or descent is None) and standard is not None:
        ascent, descent = _get_number(standard.ascent), _get_number(standard.descent)
    if ascent is None or descent is None or ascent <= descent:
        return None
    return TextFont(codes, measured, ascent, descent, composite)


def _get_number(value: object) -> Optional[Decimal]:
    """
    Reads a number of a font's metrics.

    Args:
        value (object): The value.

    Returns:
        Optional[Decimal]: The number, or None when the value isn't one.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return Decimal(str(value))


def get_border_width(annot: Dictionary) -> Decimal:
    """
    Gets the width of a widget's border.

    Args:
        annot (Dictionary): The widget annotation.

    Returns:
        Decimal: The border style's (`/BS`) width, or 1 when the widget has a
            border color and no such width, or 0.
    """
    style = annot.get(BS)
    width = _get_number(style.get(W)) if isinstance(style, Dictionary) else None
    if width is not None:
        return max(width, Decimal(0))
    characteristics = annot.get(MK)
    if isinstance(characteristics, Dictionary) and BC in characteristics:
        return Decimal(1)
    return Decimal(0)


def draw_field_text(
    text: str,
    style: DrawingStyle,
    font: TextFont,
    box: tuple[Decimal, Decimal, Decimal, Decimal],
    border: Decimal,
    quadding: int,
    reset_text_state: bool,
    multiline: bool,
) -> Optional[bytes]:
    """
    Writes the operations that draw a text field's value.

    The text is clipped to the box, inside the border and one more point.
    Each line break in the text starts a new line, and a line that is wider
    than the clipped area, one more point in from each side, wraps at a
    space, or between characters in a word that is wider than that. The
    text state that the appearance's border and background can leave set is
    set back, as `get_state_resets` describes, and the text is black unless
    the default appearance sets the fill color space.

    Args:
        text (str): The text.
        style (DrawingStyle): The font, font size, and colors of the field's
            default appearance.
        font (TextFont): The font's codes and metrics.
        box (tuple[Decimal, Decimal, Decimal, Decimal]): The left, bottom,
            right, and top of the appearance's bounding box.
        border (Decimal): The width of the field's border.
        quadding (int): The field's quadding: 1 to center the text, 2 to
            align it right, and any other value to align it left.
        reset_text_state (bool): Whether to reset the text state, as
            `get_state_resets` describes.
        multiline (bool): Wrap lines when true. Otherwise center the line
            vertically and reduce its size if it would overflow.

    Returns:
        Optional[bytes]: The operations, each on a line of its own, or None
            when the font has no code for a character of the text, the font
            size is negative, or the box has no room for text.
    """
    left, bottom, right, top = box
    inset = border + _PADDING
    width = right - left - 2 * (inset + _PADDING)
    height = top - bottom - 2 * inset
    paragraphs = _LINE_BREAKS.split(text)
    size = Decimal(str(style.font_size))
    if (
        width <= 0
        or height <= 0
        or size < 0
        or any(character not in font.codes for character in "".join(paragraphs))
    ):
        return None

    if not multiline:
        size = min(size or _MAX_AUTO_SIZE, height * 1000 / (font.ascent - font.descent))
        units = _units(font, text)
        if units:
            size = min(size, width * 1000 / units)
        lines = [text]
        baseline = (top + bottom - (font.ascent + font.descent) * size / 1000) / 2
    else:
        if size == 0:
            size = _fit(font, paragraphs, width, height)
        lines = _wrap(font, paragraphs, size, width)
        baseline = top - inset - font.ascent * size / 1000
    operations = [
        b"q",
        _join(left + inset, bottom + inset, right - left - 2 * inset, height, b"re"),
        b"W",
        b"n",
        b"BT",
        *get_state_resets(style.colors.operations, reset_text_state, True),
        *(each.encode("latin-1") for each in style.colors.operations),
        style.font_operand.encode("latin-1") + b" " + _join(size, b"Tf"),
    ]
    for line in lines:
        if line:
            line_width = _measure(font, line, size)
            if quadding == 1:
                x = left + (right - left - line_width) / 2
            elif quadding == 2:
                x = right - inset - _PADDING - line_width
            else:
                x = left + inset + _PADDING
            operations.append(_join(1, 0, 0, 1, x, baseline, b"Tm"))
            operations.append(_encode(font, line) + b" Tj")
        baseline -= _line_height(font, size)
    operations += [b"ET", b"Q"]
    return b"\n".join(operations) + b"\n"


def _fit(
    font: TextFont, paragraphs: list[str], width: Decimal, height: Decimal
) -> Decimal:
    """
    Finds the font size of text at an automatic size.

    Args:
        font (TextFont): The font's codes and metrics.
        paragraphs (list[str]): The text's lines, between its line breaks.
        width (Decimal): The width the lines wrap at.
        height (Decimal): The height the lines must fit in.

    Returns:
        Decimal: The largest size, up to 12 points, at which the wrapped lines
            fit in the height, and each of them in the width, in steps of half
            a point, or 4 points when they fit at no larger size. A line is
            wider only if a single character or Thai cluster exceeds the width.
    """
    size = _MAX_AUTO_SIZE
    while size > _MIN_AUTO_SIZE:
        lines = _wrap(font, paragraphs, size, width)
        if len(lines) * _line_height(font, size) <= height and all(
            _measure(font, line, size) <= width for line in lines
        ):
            break
        size -= _SIZE_STEP
    return size


def _wrap(
    font: TextFont, paragraphs: list[str], size: Decimal, width: Decimal
) -> list[str]:
    """
    Wraps text into the lines that fit in a width.

    Args:
        font (TextFont): The font's codes and metrics.
        paragraphs (list[str]): The text's lines, between its line breaks.
        size (Decimal): The font size.
        width (Decimal): The width.

    Returns:
        list[str]: The lines. A line wraps at the last space before it gets
            wider than the width, which is left out, and a word wider than
            the width is broken after its last fitting character or Thai cluster, or its
            first, as `_break_word` describes.
    """
    lines = []
    for paragraph in paragraphs:
        line: Optional[str] = None
        units = Decimal(0)
        for word in paragraph.split(" "):
            word_units = _units(font, word)
            if line is not None:
                joined = units + font.widths[" "] + word_units
                if joined * size / 1000 <= width:
                    line, units = f"{line} {word}", joined
                    continue
                lines.append(line)
            line, units = word, word_units
            if units * size / 1000 > width:
                pieces, line, units = _break_word(font, word, size, width)
                lines += pieces
        lines.append(line)
    return lines


def _break_word(
    font: TextFont, word: str, size: Decimal, width: Decimal
) -> tuple[list[str], str, Decimal]:
    """
    Breaks a word that is wider than a width into lines that fit in it.

    Add widths from the start of each line, keeping Thai marks and sara am
    with their base even when that group alone exceeds the line width.

    Args:
        font (TextFont): The font's codes and metrics.
        word (str): The word.
        size (Decimal): The font size.
        width (Decimal): The width.

    Returns:
        tuple[list[str], str, Decimal]: The lines before the last, the last
            line, and its width in thousandths of the font size. Each line
            has at least one character, even when that is wider than the
            width.
    """
    pieces, start, units = [], 0, Decimal(0)
    for match in _WRAP_UNIT.finditer(word):
        index = match.start()
        advance = _units(font, match.group())
        if index > start and (units + advance) * size / 1000 > width:
            pieces.append(word[start:index])
            start, units = index, Decimal(0)
        units += advance
    return pieces, word[start:], units


def _measure(font: TextFont, text: str, size: Decimal) -> Decimal:
    """
    Measures how wide text is.

    Args:
        font (TextFont): The font's codes and metrics.
        text (str): The text, whose characters the font has codes for.
        size (Decimal): The font size.

    Returns:
        Decimal: The width.
    """
    return _units(font, text) * size / 1000


def _units(font: TextFont, text: str) -> Decimal:
    """
    Adds up the widths of the characters of text.

    Args:
        font (TextFont): The font's codes and metrics.
        text (str): The text, whose characters the font has codes for.

    Returns:
        Decimal: The width, in thousandths of the font size.
    """
    if font.composite:
        return sum(
            (font.widths.get(key, font.widths[key[-1]]) for key in glyph_keys(text)),
            Decimal(0),
        )
    return sum((font.widths[each] for each in text), Decimal(0))


def _line_height(font: TextFont, size: Decimal) -> Decimal:
    """
    Gets the distance between the baselines of two lines.

    Args:
        font (TextFont): The font's codes and metrics.
        size (Decimal): The font size.

    Returns:
        Decimal: The font size, or the height of its glyphs when that is
            larger.
    """
    return max(size, (font.ascent - font.descent) * size / 1000)


def _join(*operands: object) -> bytes:
    """
    Writes an operation, its operands and then its operator, separated by spaces.

    Args:
        *operands (object): The numbers, as int or Decimal, and the operator
            as bytes. A Decimal is rounded to three decimal places.

    Returns:
        bytes: The operation.
    """
    parts = []
    for each in operands:
        if isinstance(each, bytes):
            parts.append(each)
            continue
        text = format(Decimal(each).quantize(_ROUNDING).normalize(), "f")
        parts.append(b"0" if text == "-0" else text.encode("ascii"))
    return b" ".join(parts)


def glyph_keys(text: str) -> Iterator[str]:
    """Prefix a Thai character with the character selecting its variant.

    An upper vowel precedes its mark. Sara am follows its tone mark but
    includes a circle above the consonant, so the tone must clear it too.
    The last character of each key is always the one to extract.
    """
    for i, char in enumerate(text):
        previous = text[i - 1] if i else "\0"
        following = text[i + 1] if i + 1 < len(text) else "\0"
        mark = "\u0e48" <= char <= "\u0e4c"
        tone_before_sara_am = "\u0e48" <= char <= "\u0e4b" and following == "\u0e33"
        if (
            (char in "ญฐ" and following in _THAI_LOWER)
            or (char == "ฬ" and following in _THAI_ABOVE)
            or tone_before_sara_am
        ):
            yield following + char
        elif mark and previous in _THAI_UPPER:
            yield previous + char
        elif mark or char in _THAI_UPPER:
            base = text[i - 2] if i >= 2 and previous in _THAI_LOWER else previous
            yield base + char if base in "ปฝฟ" else char
        else:
            yield char


def glyph_suffix(key: str) -> str:
    """Select the Noto Sans Thai variant for a contextual pair."""
    if key[1] == "ฬ":
        return ".short"
    if key[1] in "ญฐ":
        return ".less"
    return ".narrow" if key[0] in "ปฝฟ" else ".small"


def _encode(font: TextFont, text: str) -> bytes:
    """
    Writes composite codes as a hex string and simple codes as a literal string.

    Args:
        font (TextFont): The font's codes and metrics.
        text (str): The text, whose characters the font has codes for.

    Returns:
        bytes: The string, with `\\`, `(` and `)` escaped, and a code outside
            printable ASCII written in octal.
    """
    if font.composite:
        codes = (font.codes.get(key, font.codes[key[-1]]) for key in glyph_keys(text))
        return b"<" + b"".join(b"%04X" % code for code in codes) + b">"
    escaped = []
    for code in bytes(font.codes[each] for each in text):
        if code in b"\\()":
            escaped.append(b"\\" + bytes([code]))
        elif 32 <= code < 127:
            escaped.append(bytes([code]))
        else:
            escaped.append(b"\\%03o" % code)
    return b"(" + b"".join(escaped) + b")"
