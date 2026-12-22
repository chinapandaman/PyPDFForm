# -*- coding: utf-8 -*-
"""Own qpdf documents, their serialization and appearance generation."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from decimal import Decimal
from io import BytesIO
from typing import Optional, TypeAlias, cast
from warnings import catch_warnings, filterwarnings

from fontTools.agl import toUnicode
from fontTools.encodings.StandardEncoding import StandardEncoding
from pikepdf import (
    AcroFormField,
    Annotation,
    Array,
    ContentStreamInlineImage,
    ContentStreamInstruction,
    Dictionary,
    Name,
    PasswordError,
    Pdf,
    PdfError,
    PikepdfError,
    Stream,
    String,
    parse_content_stream,
)

from .constants import (
    AP,
    AS,
    COMB,
    COMBO,
    DR,
    ENCODING_CODECS,
    MK,
    MULTILINE,
    AcroForm,
    BaseFont,
    BBox,
    Ch,
    DecodeParms,
    Encoding,
    ExtGState,
    Filter,
    Flags,
    Font,
    FontDescriptor,
    Length,
    N,
    R,
    Rect,
    Resources,
    Subtype,
    Tx,
    V,
)
from .content_section import (
    empty_variable_text,
    get_state_resets,
    read_variable_text,
    replace_variable_text,
    sets_fill_color,
    sets_text_state,
)
from .default_appearance import DrawingStyle, read_drawing_style, read_text_colors
from .errors import OutputError, UnsupportedFeatureError, translate
from .reportlab_fonts import STANDARD_FONTS
from .resource_names import get_new_name
from .unicode_font import EmbeddedFonts, generated_characters, outside_winansi
from .variable_text import (
    TextFont,
    draw_field_text,
    get_border_width,
    read_text_font,
)

_CharacterMap: TypeAlias = list[str] | dict[int, str]
_Instruction: TypeAlias = ContentStreamInstruction | ContentStreamInlineImage


@contextmanager
def open_pdf(data: bytes) -> Iterator[Pdf]:
    """Keep lazy reads inside the document lifetime and translate parse failures."""
    try:
        with Pdf.open(BytesIO(data)) as pdf, catch_warnings():
            # Handled by share_inline_fields and sync_acroform_fields.
            filterwarnings("ignore", message=".*/AcroForm.*")
            yield pdf
    except (PdfError, PasswordError) as error:
        if isinstance(error, OutputError):
            raise
        raise translate(
            UnsupportedFeatureError, error, f"Cannot process PDF: {error}"
        ) from error


def save_pdf(pdf: Pdf, *, fix_metadata_version: bool = True) -> bytes:
    """Serialize before closing the document that owns its objects."""
    with BytesIO() as buffer:
        try:
            pdf.save(
                buffer, deterministic_id=True, fix_metadata_version=fix_metadata_version
            )
        except PdfError as error:
            raise translate(OutputError, error, f"Cannot write PDF: {error}") from error
        return buffer.getvalue()


def decrypt(pdf: bytes) -> bytes:
    """
    Decrypts a PDF with pikepdf, which opens it with the empty password.

    pikepdf leaves the parts that the spec says aren't encrypted as they are,
    so pypdf can read the result without scrambling them. The XMP metadata
    keeps the PDF version it states.

    Args:
        pdf (bytes): The encrypted PDF.

    Returns:
        bytes: The same PDF, without encryption.
    """
    with open_pdf(pdf) as file:
        return save_pdf(file, fix_metadata_version=False)


# the position of a widget: its page's index and its index in the page's /Annots
Position = tuple[int, int]

# the character of each code from 0 to 255 in the simple font encodings a
# drawing's text is read in, empty for a code whose character isn't known
_ENCODINGS = {
    name: tuple(bytes(range(256)).decode(codec, "replace"))
    for name, codec in ENCODING_CODECS.items()
}
_STANDARD_ENCODING = tuple(toUnicode(name) for name in StandardEncoding)
_PRINTABLE_ASCII = tuple(chr(code) if 32 <= code < 127 else "" for code in range(256))
_NO_CHARACTERS = ("",) * 256
_SYMBOLIC_FONTS = {"/Symbol", "/ZapfDingbats"}
# the standard Type 1 fonts whose built-in encoding is the standard encoding
_STANDARD_FONTS = {f"/{name}" for name in STANDARD_FONTS} - _SYMBOLIC_FONTS
_SYMBOLIC_FLAG = 4
_SHOW_OPERATORS = {"Tj", "TJ", "'", '"'}
# the operators that save, restore or change the font in use
_FONT_STATE_OPERATORS = {"q", "Q", "Tf", "gs"}
_UNCLEAR_OPERATORS = {"Do", "BI", "INLINE IMAGE", "sh"}
# the types of a color space, which is a name or an array, and of a pattern,
# which is a dictionary or a stream
_COLOR_RESOURCE_TYPES = (Name, Array, Dictionary, Stream)


def generate_appearances(
    data: bytes, shown: Mapping[Position, Optional[str]]
) -> tuple[bytes, frozenset[Position]]:
    """
    Generates the appearances of the widgets that need one.

    Each widget in `shown` is a text field or dropdown, with the text it
    shows, or None when that isn't known. One is drawn when it shows some
    text and no appearance stream, or when the stream it shows, as
    `_get_shown_appearance` gets it, shows other text, as `_needs_drawing`
    describes, such as an appearance whose value `clear_variable_text`
    emptied. Other appearances are kept as they are.
    PyPDFForm draws multiline text and text outside WinAnsi, as `_draw_text`
    describes, and qpdf draws the others, as `_draw_spliced` describes. A
    dropdown is drawn with the text it shows, instead of its value.
    `/NeedAppearances` is removed, as qpdf removes it after drawing.

    Args:
        data (bytes): The PDF.
        shown (Mapping[Position, Optional[str]]): The text each text field or
            dropdown widget shows, by position.

    Returns:
        tuple[bytes, frozenset[Position]]: The PDF and the positions of the
            widgets qpdf drew.
    """
    with open_pdf(data) as pdf:
        form = pdf.acroform
        acroform = pdf.Root.get(AcroForm)
        fonts = EmbeddedFonts()
        drawn = set()
        for position, text in shown.items():
            page_index, index = position
            annot = cast("Dictionary", pdf.pages[page_index].obj.Annots[index])
            field = form.get_field_for_annotation(Annotation(annot))
            # qpdf reads the field type as `get_widget_type` does, and as none
            # for a widget it can't find a field for
            redraw = field.field_type in (Tx, Ch) and _needs_drawing(
                annot, text, acroform
            )
            if (
                redraw
                and not _draw_text(pdf, field, annot, text, acroform, fonts)
                and _draw_spliced(pdf, field, annot, text, acroform)
            ):
                drawn.add(position)
            # Clearing a value can leave an empty section that needs no drawing.
            if redraw or text == "":
                _drop_unused_fonts(pdf, annot)
        if isinstance(acroform, Dictionary) and "/NeedAppearances" in acroform:
            del acroform["/NeedAppearances"]
        return save_pdf(pdf), frozenset(drawn)


def _drop_unused_fonts(pdf: Pdf, annot: Dictionary) -> None:
    """
    Remove obsolete character maps without changing shared resources or decoration.

    A generated font's `/ToUnicode` map would otherwise reveal replaced or cleared text.
    """
    normal = _get_shown_appearance(annot)
    resources = normal.get(Resources) if normal is not None else None
    fonts = resources.get(Font) if isinstance(resources, Dictionary) else None
    if normal is None or not isinstance(fonts, Dictionary):
        return
    candidates = {name for name in set(fonts.keys()) if name.startswith("/Uni")}
    if not candidates:
        return
    try:
        for operands, _operator in parse_content_stream(normal, "Tf"):
            if operands:
                candidates.discard(str(operands[0]))
    except (PikepdfError, ValueError):
        return
    obsolete = [
        name for name in candidates if generated_characters(fonts[name]) is not None
    ]
    if obsolete:
        kept = copy_dictionary(fonts)
        for name in obsolete:
            del kept[name]
        copy = _copy_stream(pdf, normal, normal.read_bytes())
        copy[Resources] = copy_dictionary(resources)
        copy[Resources][Font] = kept
        _set_shown_appearance(annot, copy)


def _draw_text(
    pdf: Pdf,
    field: AcroFormField,
    annot: Dictionary,
    text: Optional[str],
    acroform: object,
    fonts: EmbeddedFonts,
) -> bool:
    """
    Draws multiline text and text outside WinAnsi with an embedded font.

    Embedded TrueType fonts use a separate composite font in the appearance when
    the text falls outside WinAnsi. Otherwise PyPDFForm draws the text of a
    multiline text field that isn't a comb field, as `draw_field_text`
    describes. The font is the one its default appearance (`/DA`) names, as
    `read_drawing_style` reads it. Simple fonts use the codes that
    `_get_characters` gives. Composite fonts use two-byte codes. The
    font, and the color spaces and patterns the `/DA` names, are found as
    `_find_drawing_resources` describes. The widget's appearance is the
    stream it shows, as `_get_shown_appearance` gets it. The text state is
    reset when the appearance's border and background set it, as
    `sets_text_state` describes. The text goes in a copy of the appearance,
    as `_write_text` describes.

    Args:
        pdf (Pdf): The PDF, for the copy.
        field (AcroFormField): The field the widget belongs to.
        annot (Dictionary): The widget annotation, whose appearance, if it
            shows one, `_needs_drawing` could read.
        text (Optional[str]): The text the widget shows, or None.
        acroform (object): The AcroForm dictionary, for its resources.
        fonts: TrueType files in the form resources.

    Returns:
        bool: True if PyPDFForm drew the text, or False for a widget that qpdf
            draws instead: one that isn't an eligible text field,
            whose text isn't known, that is rotated (`/MK /R`), whose default
            appearance can't be read, whose font, color spaces or patterns
            aren't found, or whose font or text `read_text_font` and
            `draw_field_text` can't use.
    """
    flags = field.flags
    characteristics = annot.get(MK)
    rotation = (
        characteristics.get(R, 0) if isinstance(characteristics, Dictionary) else 0
    )
    multiline = bool(flags & MULTILINE)
    rotated = not isinstance(rotation, int) or rotation % 360
    if field.field_type != Tx or flags & COMB or text is None or rotated:
        return False
    unicode_text = outside_winansi(text)
    if not multiline and not unicode_text:
        return False
    style = read_drawing_style(field.default_appearance)
    if style is None:
        return False
    normal = _get_shown_appearance(annot)
    found = _find_drawing_resources(
        pdf, normal, acroform, style, text, multiline, fonts if unicode_text else None
    )
    if found is None:
        return False
    style, text_font, used = found
    box = _get_box(annot, normal)
    # `_needs_drawing` read the stream, so it can be decoded
    data = normal.read_bytes() if normal is not None else None
    content = draw_field_text(
        text,
        style,
        text_font,
        box,
        get_border_width(annot),
        field.quadding,
        data is not None and sets_text_state(data),
        multiline,
    )
    if content is None:
        return False
    _write_text(pdf, annot, normal, data, content, used, box)
    return True


def _find_drawing_resources(
    pdf: Pdf,
    normal: Stream | None,
    acroform: object,
    style: DrawingStyle,
    text: str,
    multiline: bool,
    embedded: EmbeddedFonts | None,
) -> tuple[DrawingStyle, TextFont, list[tuple[str, Name, object]]] | None:
    """Prepare the style, font metrics and resources for one appearance.

    Simple fonts can come from the appearance. For Unicode text, use the
    form's full embedded font and keep any font used by the decoration
    under its original name.
    """
    try:
        font_name = Name(style.font)
    except TypeError:  # pikepdf reads a name that isn't UTF-8 only from a PDF
        return None
    font = _find_font(normal if embedded is None else None, acroform, font_name)
    colors = _find_color_resources(normal, acroform, style.colors.resources)
    if font is None or colors is None:
        return None

    if embedded is None:
        characters = _get_characters(font)
        text_font = read_text_font(font, characters) if characters is not None else None
        if text_font is None:
            return None
    else:
        result = embedded.for_text(pdf, font, text, multiline)
        if result is None:
            return None
        text_font, font = result
        alias = _get_unicode_font_name(normal)
        style = style._replace(font_operand=alias)
        font_name = Name(alias)
    return style, text_font, [(Font, font_name, font), *colors]


def _get_unicode_font_name(normal: Stream | None) -> str:
    """
    Gets a name for the full embedded font that the appearance doesn't use.

    Args:
        normal (Stream | None): The appearance, or None.

    Returns:
        str: A new name starting with `/Uni`.
    """
    resources = normal.get(Resources) if normal is not None else None
    local = resources.get(Font) if isinstance(resources, Dictionary) else None
    return get_new_name(local.keys() if isinstance(local, Dictionary) else (), "/Uni")


def _get_box(
    annot: Dictionary, normal: Optional[Stream]
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """
    Gets the bounding box a widget's appearance draws in.

    Args:
        annot (Dictionary): The widget annotation.
        normal (Optional[Stream]): The stream it shows, or None.

    Returns:
        tuple[Decimal, Decimal, Decimal, Decimal]: The left, bottom, right,
            and top of the appearance's `/BBox` or, when it has none, of a
            box at the origin the size of the widget's rectangle (`/Rect`),
            which is empty when the widget has none.
    """
    box = _read_box(normal.stream_dict.get(BBox)) if normal is not None else None
    if box is not None:
        return box
    left, bottom, right, top = _read_box(annot.get(Rect)) or (Decimal(0),) * 4
    return Decimal(0), Decimal(0), right - left, top - bottom


def _read_box(value: object) -> Optional[tuple[Decimal, Decimal, Decimal, Decimal]]:
    """
    Reads a rectangle, such as a `/BBox` or `/Rect`.

    Args:
        value (object): The value.

    Returns:
        Optional[tuple[Decimal, Decimal, Decimal, Decimal]]: Its left, bottom,
            right, and top, or None when it isn't an array of four numbers.
    """
    if not isinstance(value, Array) or len(value) != 4:
        return None
    numbers = [
        Decimal(str(each))
        for each in value
        if not isinstance(each, bool) and isinstance(each, (int, Decimal))
    ]
    if len(numbers) != 4:
        return None
    x1, y1, x2, y2 = numbers
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def _write_text(
    pdf: Pdf,
    annot: Dictionary,
    normal: Optional[Stream],
    data: Optional[bytes],
    content: bytes,
    used: list[tuple[str, Name, object]],
    box: tuple[Decimal, Decimal, Decimal, Decimal],
) -> None:
    """
    Puts the operations that draw a widget's text in a copy of its appearance.

    The operations replace the value the appearance draws, as
    `replace_variable_text` describes, keeping its border and background,
    or they replace the whole drawing when that can't be done, as qpdf
    would draw it. The copy keeps the stream's dictionary and the appearance
    other widgets share, and goes where the appearance was, as
    `_set_shown_appearance` describes. Its resources name the font, and the
    color spaces and patterns the operations use.

    Args:
        pdf (Pdf): The PDF, for the copy.
        annot (Dictionary): The widget annotation.
        normal (Optional[Stream]): The stream it shows, or None.
        data (Optional[bytes]): The stream's decoded data, or None.
        content (bytes): The operations, as `draw_field_text` writes them.
        used (list[tuple[str, Name, object]]): The resources the operations
            use, each as its category, such as `/Font`, its name, and itself.
        box (tuple[Decimal, Decimal, Decimal, Decimal]): The bounding box the
            operations draw in, for an appearance without one.
    """
    replaced = replace_variable_text(data, content) if data is not None else None
    if replaced is None:
        replaced = b"/Tx BMC\n" + content + b"EMC\n"
    if normal is not None:
        stream = _copy_stream(pdf, normal, replaced)
    else:
        stream = pdf.make_stream(replaced, Type=Name.XObject, Subtype=Name.Form)
    if _read_box(stream.get(BBox)) is None:
        stream[BBox] = Array(box)
    _add_resources(stream, used)
    _set_shown_appearance(annot, stream)


def _draw_spliced(
    pdf: Pdf,
    field: AcroFormField,
    annot: Dictionary,
    text: Optional[str],
    acroform: object,
) -> bool:
    """
    Draws a widget with qpdf, keeping the border and background of its appearance.

    The widget's appearance is the stream it shows, as
    `_get_shown_appearance` gets it, which is where qpdf draws. qpdf draws a
    value in place of the first marked content opened with `BMC`, up to its
    first `EMC`, even one that ends marked content nested in it, or after a
    drawing without one, even in a comment that ends it. So qpdf draws in a
    copy of the appearance, as `_copy_for_drawing` describes, put where the
    appearance was, as `_set_shown_appearance` describes. What it draws there
    then replaces the value in the appearance's own sections, as
    `replace_variable_text` describes, set apart with `q` and `Q` from the
    fill color and text state that the rest of the drawing can leave set, as
    `get_state_resets` describes. The copy keeps the appearance other widgets
    share, which qpdf would otherwise copy into the normal appearance (`/N`),
    in place of a dictionary of states.

    qpdf draws a new normal appearance for a widget that shows none, and a
    new appearance in place of all the widget's appearances when the value
    of the stream it shows can't be told apart from the rest, as
    `empty_variable_text` describes. The color spaces and patterns the
    default appearance (`/DA`) names are added to the resources of what qpdf
    drew, as `_find_color_resources` finds them, in the appearance or the
    form.

    Args:
        pdf (Pdf): The PDF, for the copy.
        field (AcroFormField): The field the widget belongs to.
        annot (Dictionary): The widget annotation, whose appearance, if it
            shows one, `_needs_drawing` could read.
        text (Optional[str]): The text the widget shows, or None.
        acroform (object): The AcroForm dictionary, for its resources.

    Returns:
        bool: True if qpdf drew the widget. False if the old text was
            cleared without drawing, or the appearance was removed because
            a color space or pattern was missing or its name wasn't UTF-8.
    """
    normal = _get_shown_appearance(annot)
    colors = read_text_colors(field.default_appearance)
    used = _find_color_resources(normal, acroform, colors.resources)
    if used is None:
        if AP in annot:
            del annot[AP]
        return False

    data = None
    if normal is not None:
        # `_needs_drawing` read the stream, so it can be decoded
        data = normal.read_bytes()
        cleared = empty_variable_text(data)
        if cleared is None:
            del annot[AP]
            data = None
        elif text == "" and (field.field_type == Tx or field.flags & COMBO):
            # List boxes still show their options without a selection.
            # qpdf would name a possibly missing font for an empty string.
            _set_shown_appearance(annot, _copy_stream(pdf, normal, cleared))
            return False
        else:
            # the copy has no other reference, so qpdf draws in it
            _set_shown_appearance(annot, _copy_for_drawing(pdf, normal))

    _draw(field, Annotation(annot), text)
    # qpdf draws in the stream `_get_shown_appearance` gets, or in a new
    # normal appearance, since `sync_acroform_fields` left the widget's
    # appearance a dictionary, or none
    drawing = cast("Stream", _get_shown_appearance(annot))
    if data is not None:
        # `_copy_for_drawing` gave the copy the section qpdf drew in
        content = cast("bytes", read_variable_text(drawing.read_bytes()))
        resets = get_state_resets(
            colors.operations, sets_text_state(data), sets_fill_color(data)
        )
        if resets and content:
            content = b"q\n" + b"\n".join(resets) + b"\n" + content + b"Q\n"
        # `empty_variable_text` replaced the value, so the content can be too
        drawing.write(cast("bytes", replace_variable_text(data, content)))
    _add_resources(drawing, used)
    return True


def _copy_for_drawing(pdf: Pdf, normal: Stream) -> Stream:
    """
    Copies an appearance for qpdf to draw in, without its value and decoration.

    The copy's data is only an empty variable text section, and it has the
    stream's dictionary, so qpdf finds the same box and fonts. It has its own
    resources dictionary, which qpdf names a font from `/DR` in only when
    there is one, as in a new appearance, and changes in place when it is
    direct, so the appearance's own resources, which other widgets can
    share, aren't changed. qpdf copies an indirect one before changing it.

    Args:
        pdf (Pdf): The PDF, for the copy.
        normal (Stream): The stream a widget shows.

    Returns:
        Stream: The copy.
    """
    copy = _copy_stream(pdf, normal, b"/Tx BMC\nEMC\n")
    resources = copy.get(Resources)
    if not isinstance(resources, Dictionary):
        copy[Resources] = Dictionary()
    elif not resources.is_indirect:
        fonts = resources.get(Font)
        resources = copy_dictionary(resources)
        if isinstance(fonts, Dictionary) and not fonts.is_indirect:
            resources[Font] = copy_dictionary(fonts)
        copy[Resources] = resources
    return copy


def _copy_stream(pdf: Pdf, stream: Stream, data: bytes) -> Stream:
    """
    Copies a stream's dictionary to a new stream with other data.

    Args:
        pdf (Pdf): The PDF, for the copy.
        stream (Stream): The stream.
        data (bytes): The copy's data, decoded.

    Returns:
        Stream: The copy, without the entries that describe how the stream's
            own data is stored.
    """
    copy = pdf.make_stream(data)
    for key, value in stream.stream_dict.items():
        if key not in (Length, Filter, DecodeParms):
            copy[key] = value
    return copy


def copy_dictionary(value: object) -> Dictionary:
    """
    Copies a dictionary that others can share, so the copy can be changed.

    Args:
        value (object): The resolved value.

    Returns:
        Dictionary: A direct copy, empty when the value isn't a dictionary.
    """
    if not isinstance(value, Dictionary):
        return Dictionary()
    # pikepdf accepts its own dictionaries but only declares a Mapping input.
    return Dictionary(cast("Mapping[str, object]", value))


def _find_color_resources(
    normal: Optional[Stream], acroform: object, names: list[tuple[str, str]]
) -> Optional[list[tuple[str, Name, object]]]:
    """
    Finds the color spaces and patterns that a default appearance names.

    Each is found as `_find_resource` finds it.

    Args:
        normal (Optional[Stream]): The stream the widget shows, or None for
            a widget that shows none.
        acroform (object): The AcroForm dictionary.
        names (list[tuple[str, str]]): Each resource's category and name, as
            `TextColors` gives them.

    Returns:
        Optional[list[tuple[str, Name, object]]]: Each resource, as
            `_add_resources` takes them, or None when a name isn't UTF-8 or a
            resource isn't found.
    """
    try:
        named = [(category, Name(name)) for category, name in names]
    except TypeError:  # pikepdf reads a name that isn't UTF-8 only from a PDF
        return None
    used = []
    for category, name in named:
        value = _find_resource(normal, acroform, category, name, _COLOR_RESOURCE_TYPES)
        if value is None:
            return None
        used.append((category, name, value))
    return used


def _add_resources(stream: Stream, used: list[tuple[str, Name, object]]) -> None:
    """
    Names resources in a stream's own resources, keeping the ones it has.

    The resources dictionary and each category in it are copied, since other
    streams can share them.

    Args:
        stream (Stream): The stream.
        used (list[tuple[str, Name, object]]): The resources, each as its
            category, such as `/Font`, its name, and itself.
    """
    if not used:
        return
    resources = copy_dictionary(stream.get(Resources))
    for category, name, value in used:
        entries = copy_dictionary(resources.get(category))
        entries[name] = value
        resources[category] = entries
    stream[Resources] = resources


def _draw(field: AcroFormField, annotation: Annotation, text: Optional[str]) -> None:
    """
    Draws a widget with qpdf, with a temporary value of the text it shows.

    qpdf draws a value in a stream as empty text and a dropdown's value
    instead of its displayed text, so the field gets the stream's text or
    the displayed text as a string while qpdf draws it. A stream qpdf can't
    decode stays, so it draws empty text. The field's own value is restored
    afterwards, or removed when it was inherited.

    Args:
        field (AcroFormField): The field the widget belongs to.
        annotation (Annotation): The widget.
        text (Optional[str]): The text the widget shows, or None.
    """
    owner = field.obj
    original = owner.get(V)
    value = field.value
    temporary = None
    if isinstance(value, Stream):
        with suppress(PikepdfError, ValueError):
            temporary = String(value.read_bytes())
    elif field.is_choice and text is not None and str(value) != text:
        temporary = String(text)

    if temporary is not None:
        owner[V] = temporary
    try:
        field.generate_appearance(annotation)
    finally:
        if temporary is not None:
            if original is None:
                del owner[V]
            else:
                owner[V] = original


def _needs_drawing(annot: Dictionary, text: Optional[str], acroform: object) -> bool:
    """
    Checks whether the appearance a widget shows is missing or shows other text.

    The appearance is the stream the widget shows, as `_get_shown_appearance`
    gets it. A widget that shows none needs one unless it shows no text, so
    PDF viewers keep drawing an empty field. An appearance is kept when the
    text it shows can't be compared, because the widget's text isn't known
    or `_get_drawn_text` can't read it. Otherwise it is drawn again when its
    text differs, ignoring whitespace, including an appearance that shows no
    text for a field that shows some.

    Args:
        annot (Dictionary): The widget annotation.
        text (Optional[str]): The text the widget shows, or None.
        acroform (object): The AcroForm dictionary, for its fonts.

    Returns:
        bool: True if the widget should be drawn.
    """
    normal = _get_shown_appearance(annot)
    if normal is None:
        return text != ""
    drawn = _get_drawn_text(normal, acroform)
    if text is None or drawn is None:
        return False
    return "".join(text.split()) != "".join(drawn.split())


def _get_shown_appearance(annot: Dictionary) -> Optional[Stream]:
    """
    Gets the stream a widget shows, as qpdf finds the one it draws in.

    That is its normal appearance (`/N`), when it is a stream, or the stream
    of the state that its appearance state (`/AS`) names, when `/N` is a
    dictionary of states.

    Args:
        annot (Dictionary): The widget annotation.

    Returns:
        Optional[Stream]: The stream, or None when the widget shows none.
    """
    appearance = annot.get(AP)
    normal = appearance.get(N) if isinstance(appearance, Dictionary) else None
    state = annot.get(AS)
    if isinstance(normal, Dictionary) and isinstance(state, Name):
        normal = normal.get(state)
    return normal if isinstance(normal, Stream) else None


def _set_shown_appearance(annot: Dictionary, stream: Stream) -> None:
    """
    Puts a stream in place of the one a widget shows.

    The stream goes where `_get_shown_appearance` gets the one the widget
    shows, or in the normal appearance (`/N`) of a widget that shows none,
    as qpdf puts a new appearance. The appearance dictionary and the
    dictionary of states are copied, since other widgets can share them, so
    the other appearances and states are kept.

    Args:
        annot (Dictionary): The widget annotation.
        stream (Stream): The stream.
    """
    appearance = copy_dictionary(annot.get(AP))
    states = appearance.get(N)
    if isinstance(states, Dictionary) and _get_shown_appearance(annot) is not None:
        states = copy_dictionary(states)
        # `_get_shown_appearance` found the state `/AS` names
        states[cast("Name", annot[AS])] = stream
        appearance[N] = states
    else:
        appearance[N] = stream
    annot[AP] = appearance


def _get_drawn_text(normal: Stream, acroform: object) -> Optional[str]:
    """
    Reads the text an appearance shows in its variable text sections.

    A section is marked `/Tx BMC ... EMC`, and the text of each is read. An
    appearance without one is read whole. The font is followed from the
    start of the stream, since a font set before a section is still in use
    in it, and `Q` restores the font `q` saved.

    Args:
        normal (Stream): The stream a widget shows.
        acroform (object): The AcroForm dictionary, for its fonts.

    Returns:
        Optional[str]: The text, empty for an appearance that shows none, or
            None when it can't be parsed, draws images, XObjects or shading
            there, has an operand of the wrong type for showing text in an
            array, or shows text without a font, in a font it doesn't know,
            as `_find_font`, `_get_characters` and `_sets_font` describe, or
            in codes whose characters aren't known.
    """
    try:
        operations = list(parse_content_stream(normal))
    except (PikepdfError, ValueError):
        return None

    inside = _find_variable_texts(operations)
    parts: list[str] = []
    characters: _CharacterMap | None = None
    saved: list[_CharacterMap | None] = []
    for index, instruction in enumerate(operations):
        operator, operands = str(instruction.operator), instruction.operands
        if operator in _FONT_STATE_OPERATORS:
            characters = _follow_font(normal, acroform, instruction, characters, saved)
        elif not inside[index]:
            continue
        elif operator in _UNCLEAR_OPERATORS:
            return None
        elif operator in _SHOW_OPERATORS and operands:
            text = _decode_operands(characters, instruction)
            if text is None:
                return None
            parts.append(text)
    return " ".join(parts)


def _follow_font(
    normal: Stream,
    acroform: object,
    instruction: _Instruction,
    characters: _CharacterMap | None,
    saved: list[_CharacterMap | None],
) -> _CharacterMap | None:
    """
    Follows the font in use through a `q`, `Q`, `Tf` or `gs` operation.

    `q` saves the font's characters in `saved` and `Q` restores the last
    ones saved. A `Tf` with a name selects that font, and one without a name,
    or a `gs` that sets a font, as `_sets_font` describes, leaves no known
    font. Other operations leave the font as it is.

    Args:
        normal (Stream): The stream a widget shows.
        acroform (object): The AcroForm dictionary, for its fonts.
        instruction (_Instruction): The operation.
        characters (_CharacterMap | None): The characters of the font in use.
        saved (list[_CharacterMap | None]): The characters `q` saved, changed
            in place.

    Returns:
        _CharacterMap | None: The characters of the font in use after the
            operation, or None without a known font.
    """
    operator, operands = str(instruction.operator), instruction.operands
    if operator == "q":
        saved.append(characters)
    elif operator == "Q" and saved:
        return saved.pop()
    elif operator == "Tf" and operands:
        return _get_font_characters(normal, acroform, operands[0])
    elif operator == "gs" and operands and _sets_font(normal, operands[0]):
        return None
    return characters


def _get_font_characters(
    normal: Stream, acroform: object, font_name: object
) -> _CharacterMap | None:
    """
    Gets the characters of the font a `Tf` selects.

    Args:
        normal (Stream): The stream a widget shows.
        acroform (object): The AcroForm dictionary, for its fonts.
        font_name (object): The `Tf`'s first operand.

    Returns:
        _CharacterMap | None: The characters, as `_get_characters` or
            `generated_characters` reads them, or None when the operand isn't
            a name or the font isn't known.
    """
    if not isinstance(font_name, Name):
        return None
    font = _find_font(normal, acroform, font_name)
    return _get_characters(font) or generated_characters(font)


def _decode_operands(
    characters: _CharacterMap | None, instruction: _Instruction
) -> Optional[str]:
    """
    Reads the text that a text-showing operation shows.

    Args:
        characters (_CharacterMap | None): The characters of the font in use.
        instruction (_Instruction): The operation, such as a `Tj` or `TJ`,
            whose operands aren't empty.

    Returns:
        Optional[str]: The text, or None without a known font, when the
            operand isn't an array of strings for `TJ`, or when a code's
            character isn't known.
    """
    operands = instruction.operands
    strings = operands[0] if str(instruction.operator) == "TJ" else Array(operands[-1:])
    if characters is None or not isinstance(strings, Array):
        return None
    return _decode(characters, strings)


def _decode(characters: _CharacterMap, strings: Array) -> Optional[str]:
    """
    Reads the text that the strings of a text-showing operator show.

    Args:
        characters: Single-byte codes from `_get_characters` or two-byte
            codes from `generated_characters`.
        strings (Array): The strings, and the numbers between them in a `TJ`
            array.

    Returns:
        Optional[str]: The text, or None when a code's character isn't known.
    """
    codes = b"".join(bytes(each) for each in strings if isinstance(each, String))
    if isinstance(characters, dict):
        if len(codes) % 2:
            return None
        shown = [
            characters.get(int.from_bytes(codes[i : i + 2], "big"), "")
            for i in range(0, len(codes), 2)
        ]
    else:
        shown = [characters[code] for code in codes]
    return None if "" in shown else "".join(shown)


def _find_variable_texts(operations: list) -> list[bool]:
    """
    Finds the operations in the variable text sections of a parsed appearance.

    Args:
        operations (list): The appearance's content stream operations.

    Returns:
        list[bool]: Whether each operation is in a section, between a `/Tx
            BMC` and its matching `EMC` or the end of the stream when it has
            none. Every operation of an appearance without a section is in
            one, so all of it is read.
    """
    inside, depth, found = [False] * len(operations), 0, False
    for index, (operands, operator) in enumerate(operations):
        name = str(operator)
        if depth:
            depth += name in ("BMC", "BDC")
            depth -= name == "EMC"
            inside[index] = depth > 0
        elif name == "BMC" and operands and operands[0] == Name.Tx:
            depth, found = 1, True
    return inside if found else [True] * len(operations)


def _sets_font(normal: Stream, name: object) -> bool:
    """
    Checks whether the graphics state that a `gs` operator sets has a font.

    Args:
        normal (Stream): The stream a widget shows, for its graphics states.
        name (object): The operator's operand, the graphics state's name.

    Returns:
        bool: True if the graphics state, found by its name in the
            appearance's resources, sets a font.
    """
    state = (
        _find_resource(normal, None, ExtGState, name, (Dictionary,))
        if isinstance(name, Name)
        else None
    )
    return isinstance(state, Dictionary) and Font in state


def _find_font(
    normal: Optional[Stream], acroform: object, font_name: Name
) -> Optional[Dictionary]:
    """
    Finds the font that an appearance names, as `_find_resource` finds it.

    Args:
        normal (Optional[Stream]): The stream the widget shows, or None for
            a widget that shows none.
        acroform (object): The AcroForm dictionary.
        font_name (Name): The font's resource name, as `Tf` uses it.

    Returns:
        Optional[Dictionary]: The font, or None when it isn't found.
    """
    font = _find_resource(normal, acroform, Font, font_name, (Dictionary,))
    return font if isinstance(font, Dictionary) else None


def _find_resource(
    normal: Optional[Stream],
    acroform: object,
    category: str,
    name: Name,
    kinds: tuple[type, ...],
) -> Optional[object]:
    """
    Finds a resource that an appearance names.

    The resource is looked up in the appearance's resources, then in the
    AcroForm's default resources (`/DR`).

    Args:
        normal (Optional[Stream]): The stream the widget shows, or None for
            a widget that shows none.
        acroform (object): The AcroForm dictionary.
        category (str): The kind of resource, such as `/Font`.
        name (Name): The resource's name, as the operations use it.
        kinds (tuple[type, ...]): The types the resource can have.

    Returns:
        Optional[object]: The first resource of one of the types, or None
            when there is none.
    """
    stream_dict = normal.stream_dict if normal is not None else None
    for owner, key in ((stream_dict, Resources), (acroform, DR)):
        resources = owner.get(key) if isinstance(owner, Dictionary) else None
        entries = resources.get(category) if isinstance(resources, Dictionary) else None
        value = entries.get(name) if isinstance(entries, Dictionary) else None
        if isinstance(value, kinds):
            return value
    return None


def _get_characters(font: Optional[Dictionary]) -> Optional[list[str]]:
    """
    Gets the characters that the codes of a font show.

    Only the printable ASCII characters of a font that isn't found are known.
    `/WinAnsiEncoding` and `/MacRomanEncoding` give the characters, and a
    font whose encoding names neither uses its built-in encoding, as
    `_get_built_in_characters` describes. The glyphs its `/Differences`
    names change them, as `_apply_differences` describes.

    Args:
        font (Optional[Dictionary]): The font, as `_find_font` finds it.

    Returns:
        Optional[list[str]]: The character of each code from 0 to 255, empty
            for a code whose character isn't known, or None for a composite
            (`/Type0`) font or `/Differences` that isn't an array of codes
            and glyph names.
    """
    if font is None:
        return list(_PRINTABLE_ASCII)
    if font.get(Subtype) == "/Type0":
        return None
    encoding, differences = font.get(Encoding), None
    if isinstance(encoding, Dictionary):
        differences = encoding.get("/Differences")
        encoding = encoding.get("/BaseEncoding")
    characters = list(_ENCODINGS.get(str(encoding)) or _get_built_in_characters(font))
    if differences is None:
        return characters
    return _apply_differences(characters, differences)


def _get_built_in_characters(font: Dictionary) -> tuple[str, ...]:
    """
    Gets the characters of a simple font's built-in encoding.

    A standard Type 1 font, such as Helvetica, uses the standard encoding.
    PDF viewers read the codes of other fonts in different encodings, which
    agree only on the printable ASCII characters, so other codes aren't
    known. The codes of a symbolic font, such as Symbol or one whose
    descriptor's flags say so, aren't known.

    Args:
        font (Dictionary): The font.

    Returns:
        tuple[str, ...]: The character of each code from 0 to 255, empty for
            a code whose character isn't known.
    """
    descriptor = font.get(FontDescriptor)
    flags = descriptor.get(Flags) if isinstance(descriptor, Dictionary) else None
    base_font = str(font.get(BaseFont))
    if base_font in _SYMBOLIC_FONTS or (
        isinstance(flags, int) and flags & _SYMBOLIC_FLAG
    ):
        return _NO_CHARACTERS
    if font.get(Subtype) == "/Type1" and base_font in _STANDARD_FONTS:
        return _STANDARD_ENCODING
    return _PRINTABLE_ASCII


def _apply_differences(
    characters: list[str], differences: object
) -> Optional[list[str]]:
    """
    Gives the codes that an encoding's `/Differences` lists their glyphs' characters.

    Each code is followed by the names of the glyphs of it and the codes
    after it. fontTools reads a name as Adobe's glyph list does, and a name
    it doesn't know, such as `.notdef`, gives a code whose character isn't
    known.

    Args:
        characters (list[str]): The character of each code from 0 to 255,
            changed in place.
        differences (object): The encoding's `/Differences`.

    Returns:
        Optional[list[str]]: The characters, or None when `/Differences`
            isn't an array of codes and glyph names, or names a glyph for a
            code past 255.
    """
    if not isinstance(differences, Array):
        return None
    code = 0
    for item in differences:
        if isinstance(item, int):
            code = int(item)
        elif isinstance(item, Name) and 0 <= code < len(characters):
            characters[code] = toUnicode(str(item)[1:])
            code += 1
        else:
            return None
    return characters
