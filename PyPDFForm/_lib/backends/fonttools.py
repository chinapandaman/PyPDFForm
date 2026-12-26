"""
Read TrueType fonts, and load fontTools' tables of glyph names, encodings and scripts on first use.

This is the only module that imports fontTools. Only generated appearances
use the tables, to read and draw text, so importing PyPDFForm doesn't load
`fontTools.agl`, `fontTools.encodings` or `fontTools.unicodedata`. Get these
tables from this module rather than importing those modules at the top of
another one.
"""

from collections.abc import Iterable, Mapping
from decimal import Decimal
from functools import cache
from io import BytesIO
from struct import error as struct_error
from typing import Protocol, TypeAlias, cast

from fontTools.ttLib import TTFont, TTLibError

_FONT_HEAD = "head"
_FONT_CMAP = "cmap"
_FONT_HMTX = "hmtx"
_FONT_NOTDEF = ".notdef"

ENCODING_TABLE_SIZE = 256
_EM_TO_PDF_FACTOR = 1000

# the errors fontTools raises for a malformed file, whose tables it reads when
# they are first used, and also checks with assertions
_FONT_ERRORS = (
    AssertionError,
    TTLibError,
    KeyError,
    struct_error,
    IndexError,
    ValueError,
)

# a TrueType file as fontTools reads it, named for modules that don't import fontTools
TrueTypeFont: TypeAlias = TTFont


class _FontHeadTable(Protocol):  # pylint: disable=too-few-public-methods
    """fontTools populates this field dynamically when reading the head table."""

    unitsPerEm: int  # noqa: N815


def glyph_names() -> Mapping[int, str]:
    """
    Gives the glyph names of Adobe's glyph list.

    Returns:
        Mapping[int, str]: The glyph name of each code point that has one.
    """
    from fontTools.agl import UV2AGL  # pylint: disable=import-outside-toplevel

    return UV2AGL


def glyph_character(name: str) -> str:
    """
    Gives the characters of a glyph name.

    fontTools reads the name as Adobe's glyph list does, which also decodes
    names such as `uni0E01`, `u1F600` and `f_i`.

    Args:
        name (str): The glyph name, without the leading `/`.

    Returns:
        str: The characters, or an empty string for a name that isn't known,
            such as `.notdef`.
    """
    from fontTools.agl import toUnicode  # pylint: disable=import-outside-toplevel

    return toUnicode(name)


@cache
def standard_encoding() -> tuple[str, ...]:
    """
    Gives the characters of the standard encoding.

    Returns:
        tuple[str, ...]: The character of each code from 0 to 255, empty for
            a code the encoding doesn't define.
    """
    from fontTools.encodings.StandardEncoding import StandardEncoding  # pylint: disable=import-outside-toplevel

    return tuple(glyph_character(name) for name in StandardEncoding)


def unicode_scripts(text: str) -> set[str]:
    """
    Gives the Unicode scripts of a text's characters.

    Args:
        text (str): The text.

    Returns:
        set[str]: The ISO 15924 code of each character's script, such as
            `Latn`.
    """
    from fontTools.unicodedata import script  # pylint: disable=import-outside-toplevel

    return {script(character) for character in text}


def compute_font_glyph_widths(ttf_file: BytesIO, missing_width: float) -> list[float]:
    """
    Computes the advance widths for all glyphs in a TrueType font, scaled for PDF text space.

    This function utilizes the `fontTools` library to parse the provided TTF stream
    and extract necessary metrics from the 'head', 'cmap', and 'hmtx' tables.
    It calculates the width for each glyph based on its advance width and the font's
    `unitsPerEm`, then scales these widths to a 1000-unit text space, which is standard
    for PDF font metrics.

    If any of the required font tables ('head', 'cmap', 'hmtx') are missing, the
    function returns a list populated with a specified `missing_width` for all expected
    glyphs. When the tables exist, widths are generated from the best cmap for codepoints
    in the 0-255 WinAnsi range.

    Args:
        ttf_file (BytesIO): A BytesIO stream containing the TrueType Font (TTF) data.
                            This stream should be seekable and readable.
        missing_width (float): The default width to be used for all glyphs if the
                                necessary font tables (head, cmap, hmtx) are not found
                                within the TTF file.

    Returns:
        list[float]: A list of floats, where each float represents the scaled advance
                     width of a glyph in PDF text space units (1000 units per EM).
                     The list covers the codes from 0 to 255.
                     If font tables are missing, the list will be filled with `missing_width`.
    """
    font = TTFont(ttf_file)
    head_table = font.get(_FONT_HEAD)
    cmap_table = font.get(_FONT_CMAP)
    hmtx_table = font.get(_FONT_HMTX)

    widths: list[float] = []
    if head_table and cmap_table and hmtx_table:
        cmap = cmap_table.getBestCmap()
        if cmap:
            units_per_em: int = cast("_FontHeadTable", head_table).unitsPerEm or 1

            for codepoint in range(ENCODING_TABLE_SIZE):
                glyph_name: str = cmap.get(codepoint, _FONT_NOTDEF)
                advance_width, _ = hmtx_table[glyph_name]
                pdf_width: float = (advance_width / units_per_em) * _EM_TO_PDF_FACTOR
                widths.append(pdf_width)
    else:
        widths: list[float] = [missing_width] * ENCODING_TABLE_SIZE

    return widths


def read_truetype(data: bytes) -> TrueTypeFont | None:
    """
    Reads a TrueType file.

    fontTools reads each table when it is first used, so `read_glyphs` can
    still find one malformed.

    Args:
        data (bytes): The file.

    Returns:
        TrueTypeFont | None: The font, or None when fontTools can't read the
            file.
    """
    try:
        return TTFont(BytesIO(data))
    except _FONT_ERRORS:
        return None


def read_glyphs(
    font: TrueTypeFont,
    characters: list[str],
    variants: Iterable[tuple[str, tuple[str, bool]]],
) -> tuple[list[str], list[Decimal], list[int]] | None:
    """
    Reads the glyphs of characters, and of the variants of them that a TrueType font has.

    A character's glyph is the one the font's best Unicode cmap gives it. A
    variant's glyph is named by its character's glyph and a suffix, such as
    `.less`. The font has the variant when it has that glyph with the
    advance width the variant needs: more than zero for one that has an
    advance, and zero for one that doesn't.

    Args:
        font (TrueTypeFont): The font, as `read_truetype` reads it.
        characters (list[str]): The characters, each once.
        variants (Iterable[tuple[str, tuple[str, bool]]]): Each variant's
            key, whose last character is the one it replaces, with the
            suffix of its glyph name and whether the glyph has an advance
            width. They're read only once every character has a glyph, so
            text whose font lacks one isn't scanned for variants. A key given
            more than once is read at its first place, with its last suffix.

    Returns:
        tuple[list[str], list[Decimal], list[int]] | None: The characters
            followed by the keys of the variants the font has, the advance
            width of each one's glyph in thousandths of an em, rounded to
            three places, and each glyph's ID. None when a character has no
            glyph, or a glyph without metrics, the font's units per em are
            zero, or fontTools can't read a table it needs.
    """
    try:
        return _read_glyphs(font, characters, variants)
    except _FONT_ERRORS:
        return None


def _read_glyphs(
    font: TrueTypeFont,
    characters: list[str],
    variants: Iterable[tuple[str, tuple[str, bool]]],
) -> tuple[list[str], list[Decimal], list[int]] | None:
    """
    Reads the glyphs as `read_glyphs` describes, raising fontTools' errors.

    Args:
        font (TrueTypeFont): The font.
        characters (list[str]): The characters, each once.
        variants (Iterable[tuple[str, tuple[str, bool]]]): The variants,
            as `read_glyphs` takes them.

    Returns:
        tuple[list[str], list[Decimal], list[int]] | None: The keys, widths
            and glyph IDs, as `read_glyphs` gives them, or None.
    """
    cmap = font.getBestCmap() or {}
    advances = font[_FONT_HMTX].metrics
    keys = list(characters)
    glyphs: list[str] = []
    for character in characters:
        glyph = cmap.get(ord(character))
        if glyph is None or glyph not in advances or glyph == _FONT_NOTDEF:
            return None
        glyphs.append(glyph)
    for key, (suffix, has_advance) in dict(variants).items():
        alternate = cmap[ord(key[-1])] + suffix
        if alternate in advances and (
            advances[alternate][0] > 0 if has_advance else advances[alternate][0] == 0
        ):
            keys.append(key)
            glyphs.append(alternate)
    if not (units := cast("_FontHeadTable", font[_FONT_HEAD]).unitsPerEm):
        return None
    scale = Decimal(_EM_TO_PDF_FACTOR) / units
    widths = [round(advances[g][0] * scale, 3) for g in glyphs]
    return keys, widths, [font.getGlyphID(g) for g in glyphs]
