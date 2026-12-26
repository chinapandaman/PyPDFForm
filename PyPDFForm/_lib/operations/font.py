"""
Validate TrueType fonts and embed them in PDF AcroForm resources.

This module reads font names and glyph widths, adds metrics for field
appearances and delegates temporary ReportLab registration to
`backends.reportlab.fonts`.
"""

from io import BytesIO
from re import sub
from typing import Protocol, cast
from zlib import compress

from fontTools.ttLib import TTFont as FT_TTFont
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    StreamObject,
)

from ..backends.pypdf.adapter import (
    add_object,
    edit_pdf,
    read_pdf,
    reading_pdf,
    write_pdf,
)
from ..backends.reportlab.fonts import get_base_font_name, temporary_font_registration
from ..core.cache import cached
from ..core.pdf_names import (
    DR,
    AcroForm,
    BaseFont,
    Encoding,
    Fields,
    Filter,
    FirstChar,
    FlateDecode,
    Font,
    FontDescriptor,
    FontFile2,
    FontName,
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
from ..model.raw.text import RawText
from ..pdf.form_fonts import get_font_names_in_use, get_new_font_name
from .blank import BlankPage
from .draw import create_watermarks_and_draw

_FONT_HEAD = "head"
_FONT_CMAP = "cmap"
_FONT_HMTX = "hmtx"
_FONT_NOTDEF = ".notdef"

_FIRST_CHAR_CODE = 0
_LAST_CHAR_CODE = 255
ENCODING_TABLE_SIZE = 256
_EM_TO_PDF_FACTOR = 1000
DEFAULT_ASSUMED_GLYPH_WIDTH = 300


class FontHeadTable(Protocol):  # pylint: disable=too-few-public-methods
    """fontTools populates this field dynamically when reading the head table."""

    unitsPerEm: int  # noqa: N815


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
    reader = read_pdf(pdf)
    first_page = reader.get_page(0)

    resources = cast("DictionaryObject", first_page[Resources])
    fonts = cast("DictionaryObject", resources[Font])
    for entry in fonts.values():
        font = cast("DictionaryObject", entry.get_object())
        if (
            FontDescriptor in font
            and sub(r"^[A-Z]{6}\+", "", cast("NameObject", font[BaseFont])[1:])
            == base_font_name[1:]
        ):
            font_descriptor_params = dict(
                cast("DictionaryObject", font[FontDescriptor])
            )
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
                     The list covers glyphs from `_FIRST_CHAR_CODE` to `_LAST_CHAR_CODE`.
                     If font tables are missing, the list will be filled with `missing_width`.
    """
    font = FT_TTFont(ttf_file)
    head_table = font.get(_FONT_HEAD)
    cmap_table = font.get(_FONT_CMAP)
    hmtx_table = font.get(_FONT_HMTX)

    widths: list[float] = []
    if head_table and cmap_table and hmtx_table:
        cmap = cmap_table.getBestCmap()
        if cmap:
            units_per_em: int = cast("FontHeadTable", head_table).unitsPerEm or 1

            for codepoint in range(ENCODING_TABLE_SIZE):
                glyph_name: str = cmap.get(codepoint, _FONT_NOTDEF)
                advance_width, _ = hmtx_table[glyph_name]
                pdf_width: float = (advance_width / units_per_em) * _EM_TO_PDF_FACTOR
                widths.append(pdf_width)
    else:
        widths: list[float] = [missing_width] * ENCODING_TABLE_SIZE

    return widths


@cached
def _get_watermark_with_font(ttf_stream: bytes) -> bytes:
    """
    Creates a watermark PDF with a single space character using the specified font.

    This function is primarily used to generate a dummy PDF page that includes
    a specific font. `register_font_acroform` can then inspect that page's font
    resources for descriptor values needed when `/NeedAppearances` support is
    requested. The result can be reused while caching is enabled.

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


@cached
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
        _get_watermark_with_font(ttf_stream), get_base_font_name(ttf_stream)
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
                NameObject(FirstChar): NumberObject(_FIRST_CHAR_CODE),
                NameObject(LastChar): NumberObject(_LAST_CHAR_CODE),
                NameObject(Widths): ArrayObject(FloatObject(width) for width in widths),
            }
        )


def _form_fonts(root: DictionaryObject) -> DictionaryObject:
    """Read the required font dictionary, letting missing entries raise KeyError."""
    form = cast("DictionaryObject", root[AcroForm])
    resources = cast("DictionaryObject", form[DR])
    return cast("DictionaryObject", resources[Font])


@cached
def add_font_metrics(pdf: bytes, fonts: tuple[tuple[str, bytes], ...]) -> bytes:
    """
    Adds the font metrics that appearance generation uses to registered fonts.

    `register_font_acroform` adds these metrics only when `need_appearances` is
    enabled. This adds the same entries to fonts registered without them, so each
    font keeps its AcroForm resource name. The result can be reused while
    caching is enabled.

    Args:
        pdf (bytes): The PDF file data.
        fonts (tuple[tuple[str, bytes], ...]): Pairs of an AcroForm font resource
            name, such as `/F1`, and the TTF stream registered under it.

    Returns:
        bytes: The PDF with the font metrics added.
    """
    writer = edit_pdf(pdf)
    resources = _form_fonts(writer.root_object)
    for name, ttf_stream in fonts:
        font_dict = cast("DictionaryObject", resources[name])
        _add_metrics(
            font_dict, cast("DictionaryObject", font_dict[FontDescriptor]), ttf_stream
        )

    return write_pdf(writer)


def register_font_acroform(
    pdf: bytes, ttf_stream: bytes, need_appearances: bool
) -> tuple:
    """
    Registers a TrueType font within the PDF's AcroForm dictionary.

    This allows the font to be used when filling form fields within the PDF.
    The function embeds a compressed TTF stream, creates the font descriptor and
    font dictionary, ensures the AcroForm default resources exist, and stores the
    font under the lowest `/F#` key that is free. A key is free when it is no font
    of the AcroForm and no field or annotation uses it. A field can use a font that
    the AcroForm doesn't have, and a viewer then draws it in a fallback font, so
    the new font doesn't take that name. When `need_appearances` is enabled,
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
    base_font_name = get_base_font_name(ttf_stream)
    writer = edit_pdf(pdf)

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
    font_file_ref = add_object(writer, font_file_stream)

    font_descriptor = DictionaryObject()
    font_descriptor.update(
        {
            NameObject(Type): NameObject(FontDescriptor),
            NameObject(FontName): NameObject(base_font_name),
            NameObject(FontFile2): font_file_ref,
        }
    )
    font_descriptor_ref = add_object(writer, font_descriptor)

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

    font_dict_ref = add_object(writer, font_dict)

    if AcroForm not in writer.root_object:
        writer.root_object[NameObject(AcroForm)] = DictionaryObject(
            {NameObject(Fields): ArrayObject([])}
        )
    acroform = cast("DictionaryObject", writer.root_object[AcroForm])

    if DR not in acroform:
        acroform[NameObject(DR)] = DictionaryObject()
    dr = cast("DictionaryObject", acroform[DR])

    if Font not in dr:
        dr[NameObject(Font)] = DictionaryObject()
    fonts = cast("DictionaryObject", dr[Font])

    new_font_name = get_new_font_name({*fonts, *get_font_names_in_use(writer)})
    fonts[NameObject(new_font_name)] = font_dict_ref

    return write_pdf(writer), new_font_name


@reading_pdf()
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
    reader = read_pdf(pdf)
    try:
        fonts = _form_fonts(reader.root_object)
    except KeyError:
        return set()

    # pypdf decodes escapes in names, such as #20 for a space
    return {NameObject(key).renumber().decode() for key in fonts}


@reading_pdf()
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
    reader = read_pdf(pdf)
    try:
        fonts = _form_fonts(reader.root_object)
    except KeyError:
        return {}

    result = {}
    for key, value in fonts.items():
        # pypdf decodes escapes in names, such as #20 for a space
        base = cast("DictionaryObject", value)[BaseFont]
        result[cast("NameObject", base).replace("/", "")] = (
            NameObject(key).renumber().decode()
        )

    return result
