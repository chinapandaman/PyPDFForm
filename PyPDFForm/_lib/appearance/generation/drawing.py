"""Draw the text of a widget's appearance, with PyPDFForm's layout or with qpdf."""

from contextlib import suppress
from decimal import Decimal
from typing import cast

from pikepdf import (
    AcroFormField,
    Annotation,
    Array,
    Dictionary,
    Name,
    Pdf,
    PikepdfError,
    Stream,
    String,
)

from ...backends.pikepdf import copy_dictionary
from ...core.constants import COMB, MULTILINE
from ...core.pdf_names import (
    AP,
    AS,
    MK,
    BBox,
    DecodeParms,
    Ff,
    Filter,
    Font,
    Length,
    N,
    R,
    Rect,
    Resources,
    Tx,
    V,
)
from ...pdf.content_section import (
    empty_variable_text,
    get_state_resets,
    read_variable_text,
    replace_variable_text,
    sets_fill_color,
    sets_text_state,
)
from ...pdf.default_appearance.reads import (
    DrawingStyle,
    read_drawing_style,
    read_text_colors,
)
from ...pdf.resources.detection import get_new_name
from ..unicode_font import EmbeddedFonts, outside_winansi
from ..variable_text import TextFont, draw_field_text, get_border_width, read_text_font
from .fonts import find_font, find_resource, get_characters

# the field flag bit of a dropdown that is a combo box
COMBO = 1 << 17

# the types of a color space, which is a name or an array, and of a pattern,
# which is a dictionary or a stream
_COLOR_RESOURCE_TYPES = (Name, Array, Dictionary, Stream)


def draw_text(
    pdf: Pdf,
    field: AcroFormField,
    annot: Dictionary,
    text: str | None,
    flags: int,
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
    `get_characters` gives. Composite fonts use two-byte codes. The
    font, and the color spaces and patterns the `/DA` names, are found as
    `_find_drawing_resources` describes. The widget's appearance is the
    stream it shows, as `get_shown_appearance` gets it. The text state is
    reset when the appearance's border and background set it, as
    `sets_text_state` describes. The text goes in a copy of the appearance,
    as `_write_text` describes.

    Args:
        pdf (Pdf): The PDF, for the copy.
        field (AcroFormField): The field the widget belongs to.
        annot (Dictionary): The widget annotation, whose appearance, if it
            shows one, `fields._needs_drawing` could read.
        text (str | None): The text the widget shows, or None.
        flags (int): The field flags (`/Ff`) of the field the widget belongs
            to, as `ShownText` describes, rather than the flags of `field`.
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
    normal = get_shown_appearance(annot)
    found = _find_drawing_resources(
        pdf, normal, acroform, style, text, multiline, fonts if unicode_text else None
    )
    if found is None:
        return False
    style, text_font, used = found
    box = _get_box(annot, normal)
    # `fields._needs_drawing` read the stream, so it can be decoded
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
    font = find_font(normal if embedded is None else None, acroform, font_name)
    colors = _find_color_resources(normal, acroform, style.colors.resources)
    if font is None or colors is None:
        return None

    if embedded is None:
        characters = get_characters(font)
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
    annot: Dictionary, normal: Stream | None
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """
    Gets the bounding box a widget's appearance draws in.

    Args:
        annot (Dictionary): The widget annotation.
        normal (Stream | None): The stream it shows, or None.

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


def _read_box(value: object) -> tuple[Decimal, Decimal, Decimal, Decimal] | None:
    """
    Reads a rectangle, such as a `/BBox` or `/Rect`.

    Args:
        value (object): The value.

    Returns:
        tuple[Decimal, Decimal, Decimal, Decimal] | None: Its left, bottom,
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
    normal: Stream | None,
    data: bytes | None,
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
    `set_shown_appearance` describes. Its resources name the font, and the
    color spaces and patterns the operations use.

    Args:
        pdf (Pdf): The PDF, for the copy.
        annot (Dictionary): The widget annotation.
        normal (Stream | None): The stream it shows, or None.
        data (bytes | None): The stream's decoded data, or None.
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
        stream = copy_stream(pdf, normal, replaced)
    else:
        stream = pdf.make_stream(replaced, Type=Name.XObject, Subtype=Name.Form)
    if _read_box(stream.get(BBox)) is None:
        stream[BBox] = Array(box)
    _add_resources(stream, used)
    set_shown_appearance(annot, stream)


def draw_spliced(
    pdf: Pdf,
    field: AcroFormField,
    annot: Dictionary,
    text: str | None,
    flags: int,
    acroform: object,
) -> bool:
    """
    Draws a widget with qpdf, keeping the border and background of its appearance.

    The widget's appearance is the stream it shows, as
    `get_shown_appearance` gets it, which is where qpdf draws. qpdf draws a
    value in place of the first marked content opened with `BMC`, up to its
    first `EMC`, even one that ends marked content nested in it, or after a
    drawing without one, even in a comment that ends it. So qpdf draws in a
    copy of the appearance, as `_copy_for_drawing` describes, put where the
    appearance was, as `set_shown_appearance` describes. What it draws there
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
            shows one, `fields._needs_drawing` could read.
        text (str | None): The text the widget shows, or None.
        flags (int): The field flags (`/Ff`) of the field the widget belongs
            to, as `ShownText` describes, rather than the flags of `field`.
        acroform (object): The AcroForm dictionary, for its resources.

    Returns:
        bool: True if qpdf drew the widget. False if the old text was
            cleared without drawing, or the appearance was removed because
            a color space or pattern was missing or its name wasn't UTF-8.
    """
    normal = get_shown_appearance(annot)
    colors = read_text_colors(field.default_appearance)
    used = _find_color_resources(normal, acroform, colors.resources)
    if used is None:
        if AP in annot:
            del annot[AP]
        return False

    data = None
    if normal is not None:
        # `fields._needs_drawing` read the stream, so it can be decoded
        data = normal.read_bytes()
        cleared = empty_variable_text(data)
        if cleared is None:
            del annot[AP]
            data = None
        elif text == "" and (field.field_type == Tx or flags & COMBO):
            # List boxes still show their options without a selection.
            # qpdf would name a possibly missing font for an empty string.
            set_shown_appearance(annot, copy_stream(pdf, normal, cleared))
            return False
        else:
            # the copy has no other reference, so qpdf draws in it
            set_shown_appearance(annot, _copy_for_drawing(pdf, normal))

    _draw(field, Annotation(annot), text, flags)
    # qpdf draws in the stream `get_shown_appearance` gets, or in a new
    # normal appearance, since `sync_acroform_fields` left the widget's
    # appearance a dictionary, or none
    drawing = cast("Stream", get_shown_appearance(annot))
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
    copy = copy_stream(pdf, normal, b"/Tx BMC\nEMC\n")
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


def copy_stream(pdf: Pdf, stream: Stream, data: bytes) -> Stream:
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


def _find_color_resources(
    normal: Stream | None, acroform: object, names: list[tuple[str, str]]
) -> list[tuple[str, Name, object]] | None:
    """
    Finds the color spaces and patterns that a default appearance names.

    Each is found as `find_resource` finds it.

    Args:
        normal (Stream | None): The stream the widget shows, or None for
            a widget that shows none.
        acroform (object): The AcroForm dictionary.
        names (list[tuple[str, str]]): Each resource's category and name, as
            `TextColors` gives them.

    Returns:
        list[tuple[str, Name, object]] | None: Each resource, as
            `_add_resources` takes them, or None when a name isn't UTF-8 or a
            resource isn't found.
    """
    try:
        named = [(category, Name(name)) for category, name in names]
    except TypeError:  # pikepdf reads a name that isn't UTF-8 only from a PDF
        return None
    used = []
    for category, name in named:
        value = find_resource(normal, acroform, category, name, _COLOR_RESOURCE_TYPES)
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


def _draw(
    field: AcroFormField, annotation: Annotation, text: str | None, flags: int
) -> None:
    """
    Draws a widget with qpdf, with a temporary value and temporary flags.

    qpdf draws a value in a stream as empty text and a dropdown's value
    instead of its displayed text, so the field gets the stream's text or
    the displayed text as a string while qpdf draws it. A stream qpdf can't
    decode stays, so it draws empty text. qpdf's field of a separate widget
    with flags of its own is the widget, whose own flags it reads, so when
    they aren't the flags PyPDFForm reads, it gets those while qpdf draws,
    and a combo box isn't drawn as a list box. The field's own entries are
    restored afterwards, by value, or removed when they were inherited.

    Args:
        field (AcroFormField): The field qpdf finds for the widget.
        annotation (Annotation): The widget.
        text (str | None): The text the widget shows, or None.
        flags (int): The field flags (`/Ff`) of the field the widget belongs
            to, as `ShownText` describes.
    """
    value = field.value
    temporary: dict[str, object] = {}
    if isinstance(value, Stream):
        with suppress(PikepdfError, ValueError):
            temporary[V] = String(value.read_bytes())
    elif field.is_choice and text is not None and str(value) != text:
        temporary[V] = String(text)
    if field.flags != flags:
        temporary[Ff] = flags

    owner = field.obj
    originals = {key: owner.get(key) for key in temporary}
    for key, each in temporary.items():
        owner[key] = each
    try:
        field.generate_appearance(annotation)
    finally:
        for key, original in originals.items():
            if original is None:
                del owner[key]
            else:
                owner[key] = original


def get_shown_appearance(annot: Dictionary) -> Stream | None:
    """
    Gets the stream a widget shows, as qpdf finds the one it draws in.

    That is its normal appearance (`/N`), when it is a stream, or the stream
    of the state that its appearance state (`/AS`) names, when `/N` is a
    dictionary of states.

    Args:
        annot (Dictionary): The widget annotation.

    Returns:
        Stream | None: The stream, or None when the widget shows none.
    """
    appearance = annot.get(AP)
    normal = appearance.get(N) if isinstance(appearance, Dictionary) else None
    state = annot.get(AS)
    if isinstance(normal, Dictionary) and isinstance(state, Name):
        normal = normal.get(state)
    return normal if isinstance(normal, Stream) else None


def set_shown_appearance(annot: Dictionary, stream: Stream) -> None:
    """
    Puts a stream in place of the one a widget shows.

    The stream goes where `get_shown_appearance` gets the one the widget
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
    if isinstance(states, Dictionary) and get_shown_appearance(annot) is not None:
        states = copy_dictionary(states)
        # `get_shown_appearance` found the state `/AS` names
        states[cast("Name", annot[AS])] = stream
        appearance[N] = states
    else:
        appearance[N] = stream
    annot[AP] = appearance
