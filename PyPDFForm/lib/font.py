# -*- coding: utf-8 -*-
"""
This module provides functionalities for handling custom fonts within PDF documents.

It includes functions for registering fonts with ReportLab and within the PDF's AcroForm,
allowing these fonts to be used when filling form fields. The module also provides utilities
for extracting font information from TTF streams and managing font names within a PDF.
"""

from collections.abc import Iterable
from contextlib import contextmanager
from functools import lru_cache
from io import BytesIO
from re import fullmatch, sub
from typing import Generator
from uuid import uuid4
from zlib import compress

from fontTools.ttLib import TTFont as FT_TTFont
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    StreamObject,
)
from reportlab.pdfbase.pdfmetrics import _fonts
from reportlab.pdfbase.ttfonts import TTFError, TTFont

from .assets.blank import BlankPage
from .constants import (
    DEFAULT_ASSUMED_GLYPH_WIDTH,
    DR,
    EM_TO_PDF_FACTOR,
    ENCODING_TABLE_SIZE,
    FIRST_CHAR_CODE,
    FONT_NAME_PREFIX,
    LAST_CHAR_CODE,
    AcroForm,
    BaseFont,
    Encoding,
    Fields,
    Filter,
    FirstChar,
    FlateDecode,
    Font,
    FontCmap,
    FontDescriptor,
    FontFile2,
    FontHead,
    FontHmtx,
    FontName,
    FontNotdef,
    LastChar,
    Length,
    Length1,
    MissingWidth,
    Resources,
    Subtype,
    TrueType,
    Type,
    Widths,
    WinAnsiEncoding,
)
from .raw.text import RawText
from .watermark import create_watermarks_and_draw


@lru_cache(maxsize=8)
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
    buff = BytesIO()
    buff.write(ttf_stream)
    buff.seek(0)

    try:
        TTFont(name=font_name, filename=buff)
        result = True
    except TTFError:
        result = False

    buff.close()
    return result


def _get_additional_font_params(pdf: bytes, base_font_name: str) -> tuple:
    """
    Retrieves additional font parameters from a PDF document for a given base font name.

    This function searches the first page's font resources for a font dictionary with a
    font descriptor whose base font name, without a subset prefix such as `AAAAAA+`, is
    the provided base font name. Fonts without a descriptor, such as ReportLab's built-in
    Helvetica, are skipped. If a match is found, it extracts the font descriptor
    parameters and the font dictionary parameters so they can be copied into a new
    AcroForm font resource.

    Args:
        pdf (bytes): The PDF file data as bytes.
        base_font_name (str): The base font name to search for within the PDF's font resources.

    Returns:
        tuple: A tuple containing two dictionaries:
            - font_descriptor_params (dict): A dictionary of font descriptor parameters.
            - font_dict_params (dict): A dictionary of font dictionary parameters.
            Returns empty dictionaries if the font is not found.
    """
    font_descriptor_params = {}
    font_dict_params = {}
    reader = PdfReader(BytesIO(pdf))
    first_page = reader.get_page(0)

    for font in first_page[Resources][Font].values():
        font = font.get_object()
        if (
            FontDescriptor in font
            and sub(r"^[A-Z]{6}\+", "", font[BaseFont][1:]) == base_font_name[1:]
        ):
            font_descriptor_params = dict(font[FontDescriptor])
            # resolved, so no reference into this PDF is copied, such as /ToUnicode
            font_dict_params = {key: font[key] for key in font}
            break

    return font_descriptor_params, font_dict_params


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
                     The list covers glyphs from `FIRST_CHAR_CODE` to `LAST_CHAR_CODE`.
                     If font tables are missing, the list will be filled with `missing_width`.
    """
    font = FT_TTFont(ttf_file)
    head_table = font.get(FontHead)
    cmap_table = font.get(FontCmap)
    hmtx_table = font.get(FontHmtx)

    widths: list[float] = []
    if head_table and cmap_table and hmtx_table:
        cmap = cmap_table.getBestCmap()
        if cmap:
            units_per_em: int = head_table.unitsPerEm or 1

            for codepoint in range(ENCODING_TABLE_SIZE):
                glyph_name: str = cmap.get(codepoint, FontNotdef)
                advance_width, _ = hmtx_table[glyph_name]
                pdf_width: float = (advance_width / units_per_em) * EM_TO_PDF_FACTOR
                widths.append(pdf_width)
    else:
        widths: list[float] = [missing_width] * ENCODING_TABLE_SIZE

    return widths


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
        fonts (list[tuple[str, bytes]]): A list of tuples, each containing a font name and its TTF stream.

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


@lru_cache(maxsize=8)
def _get_watermark_with_font(ttf_stream: bytes) -> bytes:
    """
    Creates a watermark PDF with a single space character using the specified font.

    This function is primarily used to generate a dummy PDF page that includes
    a specific font. `register_font_acroform` can then inspect that page's font
    resources for descriptor values needed when `/NeedAppearances` support is
    requested. The result is cached for performance.

    Args:
        ttf_stream (bytes): The TrueType font stream to use.

    Returns:
        bytes: The watermark PDF as a byte stream.
    """
    with temporary_font_registration([("temp", ttf_stream)]) as font_mapping:
        return create_watermarks_and_draw(
            BlankPage().read(),
            [RawText(" ", 1, 0, 0, font=font_mapping["temp"]).to_draw],
        )[0]


@lru_cache(maxsize=8)
def _compress_ttf(ttf_stream: bytes) -> bytes:
    """
    Compresses a TrueType font stream for embedding in a PDF.

    Args:
        ttf_stream (bytes): The font file data in TTF format.

    Returns:
        bytes: The compressed font stream.
    """
    return compress(ttf_stream)


def _add_metrics(
    font_dict: DictionaryObject, font_descriptor: DictionaryObject, ttf_stream: bytes
) -> None:
    """
    Adds the font metrics that appearance generation uses to a font resource.

    Descriptor and font dictionary entries are copied from a temporary watermark
    generated with the same TTF, without replacing entries the resource already
    has. When the copied entries include `/Widths`, the glyph widths are computed
    from the TTF.

    Args:
        font_dict (DictionaryObject): The font dictionary to update.
        font_descriptor (DictionaryObject): The font descriptor to update.
        ttf_stream (bytes): The font file data in TTF format.
    """
    font_descriptor_params, font_dict_params = _get_additional_font_params(
        _get_watermark_with_font(ttf_stream), _get_base_font_name(ttf_stream)
    )

    font_descriptor.update(
        {k: v for k, v in font_descriptor_params.items() if k not in font_descriptor}
    )
    font_dict.update({k: v for k, v in font_dict_params.items() if k not in font_dict})

    if Widths in font_dict:
        missing_width = font_descriptor.get(MissingWidth, DEFAULT_ASSUMED_GLYPH_WIDTH)
        widths = compute_font_glyph_widths(BytesIO(ttf_stream), missing_width)

        font_dict.update(
            {
                NameObject(FirstChar): NumberObject(FIRST_CHAR_CODE),
                NameObject(LastChar): NumberObject(LAST_CHAR_CODE),
                NameObject(Widths): ArrayObject(FloatObject(width) for width in widths),
            }
        )


@lru_cache(maxsize=8)
def add_font_metrics(pdf: bytes, fonts: tuple[tuple[str, bytes], ...]) -> bytes:
    """
    Adds the font metrics that appearance generation uses to registered fonts.

    `register_font_acroform` adds these metrics only when `need_appearances` is
    enabled. This adds the same entries to fonts registered without them, so each
    font keeps its AcroForm resource name. The result is cached for performance.

    Args:
        pdf (bytes): The PDF file data.
        fonts (tuple[tuple[str, bytes], ...]): Pairs of an AcroForm font resource
            name, such as `/F1`, and the TTF stream registered under it.

    Returns:
        bytes: The PDF with the font metrics added.
    """
    writer = PdfWriter(BytesIO(pdf))
    resources = writer._root_object[AcroForm][DR][Font]  # type: ignore # noqa: SLF001 # pylint: disable=W0212
    for name, ttf_stream in fonts:
        font_dict = resources[name]
        _add_metrics(font_dict, font_dict[FontDescriptor], ttf_stream)

    with BytesIO() as f:
        writer.write(f)
        f.seek(0)
        return f.read()


def register_font_acroform(
    pdf: bytes, ttf_stream: bytes, need_appearances: bool
) -> tuple:
    """
    Registers a TrueType font within the PDF's AcroForm dictionary.

    This allows the font to be used when filling form fields within the PDF.
    The function embeds a compressed TTF stream, creates the font descriptor and
    font dictionary, ensures the AcroForm default resources exist, and stores the
    font under the next available `/F#` key. When `need_appearances` is enabled,
    descriptor and font dictionary defaults are copied from a temporary watermark
    generated with the same TTF.

    Args:
        pdf (bytes): The PDF file data as bytes. This is the PDF document that
            will be modified to include the new font.
        ttf_stream (bytes): The font file data in TTF format as bytes. This is the
            raw data of the TrueType font file.
        need_appearances (bool): If True, attempts to retrieve existing font parameters
            from the PDF's resources to ensure compatibility when appearance streams are
            required.

    Returns:
        tuple: A tuple containing the modified PDF data as bytes and the new font name
            (str) that was assigned to the registered font within the PDF.
    """
    base_font_name = _get_base_font_name(ttf_stream)
    writer = PdfWriter(BytesIO(pdf))

    font_file_stream = StreamObject()
    compressed_ttf = _compress_ttf(ttf_stream)
    font_file_stream.set_data(compressed_ttf)
    font_file_stream.update(
        {
            NameObject(Length1): NumberObject(len(ttf_stream)),
            NameObject(Length): NumberObject(len(compressed_ttf)),
            NameObject(Filter): NameObject(FlateDecode),
        }
    )
    font_file_ref = writer._add_object(font_file_stream)  # type: ignore # noqa: SLF001 # # pylint: disable=W0212

    font_descriptor = DictionaryObject()
    font_descriptor.update(
        {
            NameObject(Type): NameObject(FontDescriptor),
            NameObject(FontName): NameObject(base_font_name),
            NameObject(FontFile2): font_file_ref,
        }
    )
    font_descriptor_ref = writer._add_object(font_descriptor)  # type: ignore # noqa: SLF001 # # pylint: disable=W0212

    font_dict = DictionaryObject()
    font_dict.update(
        {
            NameObject(Type): NameObject(Font),
            NameObject(Subtype): NameObject(TrueType),
            NameObject(BaseFont): NameObject(base_font_name),
            NameObject(FontDescriptor): font_descriptor_ref,
            NameObject(Encoding): NameObject(WinAnsiEncoding),
        }
    )

    if need_appearances:
        _add_metrics(font_dict, font_descriptor, ttf_stream)

    font_dict_ref = writer._add_object(font_dict)  # type: ignore # noqa: SLF001 # # pylint: disable=W0212

    if AcroForm not in writer._root_object:  # type: ignore # noqa: SLF001 # # pylint: disable=W0212
        writer._root_object[NameObject(AcroForm)] = DictionaryObject(  # type: ignore # noqa: SLF001 # pylint: disable=W0212
            {NameObject(Fields): ArrayObject([])}
        )
    acroform = writer._root_object[AcroForm]  # type: ignore # noqa: SLF001 # # pylint: disable=W0212

    if DR not in acroform:
        acroform[NameObject(DR)] = DictionaryObject()
    dr = acroform[DR]

    if Font not in dr:
        dr[NameObject(Font)] = DictionaryObject()
    fonts = dr[Font]

    new_font_name = get_new_font_name(fonts)
    fonts[NameObject(new_font_name)] = font_dict_ref

    with BytesIO() as f:
        writer.write(f)
        f.seek(0)
        return f.read(), new_font_name


@lru_cache(maxsize=8)
def _get_base_font_name(ttf_stream: bytes) -> str:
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


def get_new_font_name(fonts: Iterable[str]) -> str:
    """
    Generates a new unique font name to avoid conflicts with existing fonts in the PDF.

    This function inspects existing AcroForm resource keys that exactly match `/F`
    followed by one or more ASCII decimal digits and returns the lowest unused
    numbered key with the same prefix. Other resource names are left unchanged
    and do not reserve a number.

    Args:
        fonts (Iterable[str]): The names of the existing fonts in the PDF.

    Returns:
        str: A new unique font name.
    """
    existing = set()
    for key in fonts:
        if isinstance(key, str) and fullmatch(rf"{FONT_NAME_PREFIX}[0-9]+", key):
            existing.add(int(key[len(FONT_NAME_PREFIX) :]))

    n = 1
    while n in existing:
        n += 1
    return f"{FONT_NAME_PREFIX}{n}"


def get_font_resource_names(pdf: bytes) -> set:
    """
    Gets the names of the font resources in a PDF document's AcroForm.

    These are the names a default appearance (`/DA`) can use, written as it
    uses them, such as `/Helv` or `/My#20Font`.

    Args:
        pdf (bytes): The PDF file data.

    Returns:
        set: The resource names, empty if the AcroForm has no font resources.
    """
    reader = PdfReader(BytesIO(pdf))
    try:
        fonts = reader.root_object[AcroForm][DR][Font]
    except KeyError:
        return set()

    # pypdf decodes escapes in names, such as #20 for a space
    return {NameObject(key).renumber().decode() for key in fonts}


def get_all_available_fonts(pdf: bytes) -> dict:
    """
    Retrieves all available fonts from a PDF document's AcroForm.

    This function extracts font resources from the PDF's AcroForm default resources
    and maps each base font name without its leading slash to the resource key used
    in the PDF, such as `/F1`. Each key is written as a PDF name, as a default
    appearance (`/DA`) uses it, so a character such as a space is escaped, as in
    `/My#20Font`.

    Args:
        pdf (bytes): The PDF file data.

    Returns:
        dict: A dictionary of available fonts, where the keys are the font names
            (without the leading slash) and the values are the corresponding font
            identifiers in the PDF. Returns an empty dictionary if no fonts are found.
    """
    reader = PdfReader(BytesIO(pdf))
    try:
        fonts = reader.root_object[AcroForm][DR][Font]
    except KeyError:
        return {}

    result = {}
    for key, value in fonts.items():
        # pypdf decodes escapes in names, such as #20 for a space
        result[value[BaseFont].replace("/", "")] = NameObject(key).renumber().decode()

    return result
