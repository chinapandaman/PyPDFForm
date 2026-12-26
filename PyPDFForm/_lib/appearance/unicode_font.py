"""Use an embedded TrueType file for text outside WinAnsi in an appearance."""

import re
from decimal import Decimal
from io import BytesIO
from struct import error as struct_error
from typing import TYPE_CHECKING, cast
from unicodedata import bidirectional

from fontTools.ttLib import TTFont, TTLibError
from pikepdf import Dictionary, Name, Pdf, PikepdfError, Stream

from ..backends.fonttools import unicode_scripts
from ..core.constants import ENCODING_CODECS
from ..core.pdf_names import (
    BaseFont,
    Encoding,
    FontDescriptor,
    FontFile2,
    Subtype,
    TrueType,
    WinAnsiEncoding,
)
from . import thai
from .variable_text import TextFont, measured_font

if TYPE_CHECKING:
    from ..operations.font import FontHeadTable


def _to_unicode(characters: list[str]) -> bytes:
    """Map the two-byte character codes back to UTF-16 for text extraction."""
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    for start in range(0, len(characters), 100):
        block = characters[start : start + 100]
        lines.append(f"{len(block)} beginbfchar")
        for code, char in enumerate(block, start + 1):
            lines.append(f"<{code:04X}> <{char.encode('utf-16-be').hex()}>")
        lines.append("endbfchar")
    lines.extend(
        ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    )
    return "\n".join(lines).encode("ascii")


def outside_winansi(text: str) -> bool:
    """Check whether the registered font's single-byte encoding can show the text."""
    try:
        text.encode(ENCODING_CODECS[WinAnsiEncoding])
    except UnicodeEncodeError:
        return True
    return False


def generated_characters(font: object) -> dict[int, str] | None:
    """Recognize only the two-byte ToUnicode format written by this module."""
    if not isinstance(font, Dictionary) or font.get(Subtype) != Name.Type0:
        return None
    stream = font.get("/ToUnicode")
    if not isinstance(stream, Stream):
        return None
    try:
        data = stream.read_bytes()
        values = re.findall(rb"^<[0-9A-F]{4}> <([0-9a-f]{4,8})>$", data, re.MULTILINE)
        characters = [
            bytes.fromhex(value.decode("ascii")).decode("utf-16-be") for value in values
        ]
    except (PikepdfError, ValueError):
        return None
    if not characters or data != _to_unicode(characters):
        return None
    return dict(enumerate(characters, 1))


# Leave bidirectional layout and scripts that need more shaping to the viewer.
_SUPPORTED = {"Zyyy", "Latn", "Grek", "Cyrl", "Thai", "Hani", "Hira", "Kana", "Hang"}
# Conjoining Hangul jamo, including extensions A and B, need syllable shaping.
_JAMO = re.compile(r"[\u1100-\u11ff\ua960-\ua97f\ud7b0-\ud7ff]")


class EmbeddedFonts:
    """Parse each embedded TrueType file at most once per generation pass."""

    def __init__(self):
        super().__init__()
        self._fonts: dict[tuple[int, int], TTFont] = {}

    def for_text(
        self, pdf: Pdf, font: Dictionary, text: str, multiline: bool
    ) -> tuple[TextFont, Dictionary] | None:
        """Use full WinAnsi TrueType form resources, including merged and reopened ones."""
        if not multiline and ("\r" in text or "\n" in text):
            return None
        if (
            _JAMO.search(text)
            or any(bidirectional(c) in ("R", "AL", "AN") for c in text)
            or not unicode_scripts(text) <= _SUPPORTED
        ):
            return None
        descriptor = font.get(FontDescriptor)
        if (
            font.get(Subtype) != TrueType
            or font.get(Encoding) != WinAnsiEncoding
            or not isinstance(font.get(BaseFont), Name)
            or re.match(r"/[A-Z]{6}\+", str(font.BaseFont))
            or not isinstance(descriptor, Dictionary)
        ):
            return None
        file = descriptor.get(FontFile2)
        if not isinstance(file, Stream):
            return None
        try:
            if file.objgen not in self._fonts:
                self._fonts[file.objgen] = TTFont(BytesIO(file.read_bytes()))
            glyphs = _read_glyphs(text, self._fonts[file.objgen])
        except (
            AssertionError,
            TTLibError,
            PikepdfError,
            KeyError,
            struct_error,
            IndexError,
            ValueError,
        ):
            # fontTools also uses assertions to validate lazy cmap and head reads.
            glyphs = None
        if glyphs is None:
            return None
        return _composite(pdf, font, descriptor, *glyphs)


def _read_glyphs(
    text: str, ttf: TTFont
) -> tuple[list[str], list[Decimal], bytes] | None:
    """Read the keys, widths and glyph IDs while checking the embedded tables."""
    cmap = ttf.getBestCmap() or {}
    advances = ttf["hmtx"].metrics
    characters = list(dict.fromkeys(text.replace("\r", "").replace("\n", "")))
    glyphs: list[str] = []
    for character in characters:
        glyph = cmap.get(ord(character))
        if glyph is None or glyph not in advances or glyph == ".notdef":
            return None
        glyphs.append(glyph)
    # Keep contextual forms under separate codes. Only bases have an advance.
    variants = {key: suffix for key, suffix in thai.glyphs(text) if suffix}
    for key, suffix in variants.items():
        alternate = cmap[ord(key[-1])] + suffix
        if alternate in advances and (
            advances[alternate][0] > 0
            if suffix in (".less", ".short")
            else advances[alternate][0] == 0
        ):
            characters.append(key)
            glyphs.append(alternate)
    if len(characters) > 65535 or not (
        units := cast("FontHeadTable", ttf["head"]).unitsPerEm
    ):
        return None
    scale = Decimal(1000) / units
    widths = [round(advances[g][0] * scale, 3) for g in glyphs]
    ids = b"\0\0" + b"".join(ttf.getGlyphID(g).to_bytes(2, "big") for g in glyphs)
    return characters, widths, ids


def _composite(
    pdf: Pdf,
    font: Dictionary,
    descriptor: Dictionary,
    characters: list[str],
    widths: list[Decimal],
    ids: bytes,
) -> tuple[TextFont, Dictionary] | None:
    """Use local codes for distinct characters, even when they share a glyph."""
    metrics = measured_font(
        {c: i for i, c in enumerate(characters, 1)},
        dict(zip(characters, widths, strict=True)),
        descriptor,
        composite=True,
    )
    if metrics is None:
        return None
    descendant = Dictionary(
        Type=Name.Font,
        Subtype=Name.CIDFontType2,
        BaseFont=font.BaseFont,
        CIDSystemInfo=Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
        FontDescriptor=descriptor,
        CIDToGIDMap=pdf.make_stream(ids),
        W=[1, widths],
    )
    resource = Dictionary(
        Type=Name.Font,
        Subtype=Name.Type0,
        BaseFont=font.BaseFont,
        Encoding=Name("/Identity-H"),
        DescendantFonts=[pdf.make_indirect(descendant)],
        ToUnicode=pdf.make_stream(_to_unicode([c[-1] for c in characters])),
    )
    return metrics, pdf.make_indirect(resource)
