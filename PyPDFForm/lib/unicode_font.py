# -*- coding: utf-8 -*-
"""Use a registered TrueType file for text outside WinAnsi in an appearance."""

from decimal import Decimal
from io import BytesIO

from fontTools.ttLib import TTFont
from pikepdf import Dictionary, Name, Pdf

from .constants import ENCODING_CODECS, WinAnsiEncoding
from .variable_text import TextFont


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


class RegisteredFonts:
    """Parse each registered file at most once per appearance generation pass."""

    def __init__(self, files: dict[str, bytes]):
        super().__init__()
        self.files = files
        self._fonts: dict[str, TTFont] = {}

    def for_text(
        self, pdf: Pdf, name: str, font: Dictionary | None, text: str, multiline: bool
    ) -> tuple[TextFont, Dictionary] | None:
        """Share the form's descriptor and file, with codes local to this appearance.

        Reserve zero for the missing glyph. Distinct characters can share a
        glyph, so assign each character its own CID and map it to a glyph ID.
        Leave the field to the viewer if even one glyph is unavailable.
        """
        if font is None or (not multiline and ("\r" in text or "\n" in text)):
            return None
        if name not in self._fonts:
            self._fonts[name] = TTFont(BytesIO(self.files[name]))
        ttf = self._fonts[name]
        cmap = ttf.getBestCmap() or {}
        characters = list(dict.fromkeys(text.replace("\r", "").replace("\n", "")))
        if len(characters) > 65535 or any(not cmap.get(ord(c)) for c in characters):
            return None
        glyphs = [cmap[ord(c)] for c in characters]
        ids = b"\0\0" + b"".join(ttf.getGlyphID(g).to_bytes(2, "big") for g in glyphs)
        scale = Decimal(1000) / ttf["head"].unitsPerEm
        widths = [round(ttf["hmtx"][g][0] * scale, 3) for g in glyphs]
        descriptor = font.FontDescriptor
        metrics = TextFont(
            {c: i for i, c in enumerate(characters, 1)},
            dict(zip(characters, widths, strict=True)),
            Decimal(descriptor.Ascent),
            Decimal(descriptor.Descent),
            composite=True,
        )
        descendant = Dictionary(
            Type=Name.Font,
            Subtype=Name.CIDFontType2,
            BaseFont=font.BaseFont,
            CIDSystemInfo=Dictionary(
                Registry="Adobe", Ordering="Identity", Supplement=0
            ),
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
            ToUnicode=pdf.make_stream(_to_unicode(characters)),
        )
        return metrics, pdf.make_indirect(resource)
