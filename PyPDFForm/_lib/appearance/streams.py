"""
Handle the appearance streams and the /NeedAppearances flag of a PDF form for
output.

`appearance_streams_handler` asks PDF viewers to draw the form's fields. With
`generate_appearance_streams`, qpdf draws the text fields and dropdowns that
need an appearance, and the appearances that qpdf cannot draw correctly are
removed again, so viewers draw those fields instead.
"""

from typing import cast

from pypdf import PdfWriter
from pypdf.generic import (
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    StreamObject,
)

from ..backends.pypdf.adapter import (
    edit_pdf,
    get_array,
    get_dictionary,
    get_entry,
    write_pdf,
)
from ..core.cache import cached
from ..core.constants import COMB, ENCODING_CODECS, MULTILINE, PASSWORD
from ..core.pdf_names import (
    AP,
    DR,
    XFA,
    AcroForm,
    Annots,
    Encoding,
    ExtGState,
    Font,
    Q,
    Resources,
    V,
)
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.text import Text
from ..pdf.content_section import font_operations
from ..pdf.fields.inheritance import resolve_inherited_entry
from ..pdf.fields.properties import parse_alignment
from ..pdf.fields.types import check_field_flag, get_field_flags, get_widget_type
from ..pdf.fields.values import (
    decode_text_stream,
    get_selected_option,
    get_shown_appearance,
    has_format_action,
)
from .generation.fields import Position, ShownText, generate_appearances


@cached
def appearance_streams_handler(pdf: bytes, generate_appearance_streams: bool) -> bytes:
    """
    Handles appearance streams and the /NeedAppearances flag for a PDF form.

    This function prepares a PDF for output by:
    1. Removing the XFA dictionary if present, as it can interfere with standard
       AcroForm processing. A null `/AcroForm` counts as none, so step 2
       adds a new one.
    2. Setting the /NeedAppearances flag in the AcroForm dictionary, which asks
       PDF viewers to generate appearance streams for form fields.
    3. Generating appearance streams with pikepdf if `generate_appearance_streams`
       is True. `generate_appearances` draws the text fields and dropdowns
       whose appearance is missing or shows other text than
       `_get_shown_text` reads, such as the ones filling changed, and keeps
       the other appearances. Then `_remove_unsupported_appearances`
       removes the ones qpdf drew that it cannot draw correctly, so PDF
       viewers draw those fields instead.

    The result can be reused while caching is enabled.

    Args:
        pdf (bytes): The PDF file content as a bytes stream.
        generate_appearance_streams (bool): Whether to generate the appearance
            streams of the text fields and dropdowns that need one.

    Returns:
        bytes: The modified PDF content as a bytes stream.
    """
    writer = edit_pdf(pdf)

    root_object = writer.root_object
    if AcroForm in root_object and get_entry(root_object, AcroForm) is None:
        del root_object[AcroForm]
    acroform = get_dictionary(root_object, AcroForm)
    if acroform is not None and XFA in acroform:
        del acroform[XFA]

    writer.set_need_appearances_writer()
    shown = _get_shown_texts(writer) if generate_appearance_streams else {}

    result = write_pdf(writer)

    if generate_appearance_streams:
        result = _remove_unsupported_appearances(*generate_appearances(result, shown))

    return result


def _get_shown_texts(writer: PdfWriter) -> dict[Position, ShownText]:
    """
    Reads displayed text and field flags by position, skipping password fields.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        dict[Position, ShownText]: The text `_get_shown_text` reads for each
            text field and dropdown widget, with the flags of its field, as
            `get_field_flags` reads them, by its page's index and its index
            in the page's `/Annots`.
    """
    shown = {}
    for page_index, page in enumerate(writer.pages):
        for index, annot in enumerate(get_array(page, Annots)):
            widget = annot.get_object()
            if isinstance(widget, DictionaryObject):
                _type = get_widget_type(widget)
                if _type not in (Text, Dropdown):
                    continue
                flags = get_field_flags(widget)
                # A password mask cannot be compared with the stored value.
                if _type is Text and flags & PASSWORD:
                    continue
                shown[(page_index, index)] = ShownText(
                    _get_shown_text(widget, _type), flags
                )
    return shown


def _get_shown_text(widget: DictionaryObject, _type: type) -> str | None:
    """
    Reads the text that a text field or dropdown widget shows.

    This is a text field's value (`/V`), or a dropdown's selected option's
    displayed text, as `get_selected_option` reads it, or its value when no
    option matches. A field without a value shows no text, unless it has a
    format action and shows an appearance stream, as `get_shown_appearance`
    gets it, which can show the placeholder that the action gives an empty
    value.

    Args:
        widget (DictionaryObject): The widget annotation.
        _type (type): The widget's middleware type, `Text` or `Dropdown`.

    Returns:
        str | None: The text, or None when it isn't known: for a field with
            a format or keystroke action, as `has_format_action` describes,
            except an empty one that shows no appearance stream, and a value
            that isn't text, such as a stream that can't be decoded.
    """
    value = resolve_entry(widget, V, None)
    if _type is Text and isinstance(value, StreamObject):
        value = decode_text_stream(value)
        if not isinstance(value, str):
            return None
    option = get_selected_option(widget) if _type is Dropdown else None
    if option is None and value in (None, ""):
        # a format action can show a placeholder, which a stream keeps
        if get_shown_appearance(widget) is not None and has_format_action(widget):
            return None
        return ""
    if has_format_action(widget):
        return None
    if option is not None:
        return option.display
    return value if isinstance(value, str) else None


def _remove_unsupported_appearances(pdf: bytes, drawn: frozenset[Position]) -> bytes:
    """
    Removes appearances that qpdf drew incorrectly so viewers can redraw them.

    qpdf draws text fields and dropdowns on one line, aligned left. Viewers
    redraw multiline and comb fields, centered or right-aligned text, and
    dropdowns whose drawn text differs from the selected label. They also
    redraw text drawn without a usable font or in a font that cannot encode it.
    Only appearances generated by qpdf are checked.

    Args:
        pdf (bytes): The PDF with generated appearance streams.
        drawn (frozenset[Position]): The positions of the widgets qpdf drew,
            as `generate_appearances` returns them.

    Returns:
        bytes: The PDF without those appearances, or `pdf` when no widget
            loses one.
    """
    if not drawn:
        return pdf

    writer = edit_pdf(pdf)
    acroform = get_dictionary(writer.root_object, AcroForm)
    removed = False
    for page_index, index in drawn:
        widget = get_array(writer.pages[page_index], Annots)[index].get_object()
        # pages can share a widget, whose appearance is then removed once
        if AP in widget and not _can_generator_draw(widget, acroform):
            del widget[AP]
            removed = True

    if not removed:
        return pdf

    return write_pdf(writer)


def _can_generator_draw(
    widget: DictionaryObject, acroform: DictionaryObject | None
) -> bool:
    """
    Checks whether qpdf's appearance of a widget shows what its field shows.

    Args:
        widget (DictionaryObject): The widget annotation, with the appearance
            qpdf generated.
        acroform (DictionaryObject | None): The AcroForm dictionary, or None.

    Returns:
        bool: False for a widget that `_remove_unsupported_appearances`
            removes the appearance of, and True otherwise.
    """
    # qpdf draws only text fields and dropdowns, as `_get_shown_texts` finds them
    _type = cast("type", get_widget_type(widget))
    multiline_or_comb = _type is Text and (
        check_field_flag(widget, MULTILINE) or check_field_flag(widget, COMB)
    )
    aligned = parse_alignment(resolve_entry(widget, Q, acroform)) in (1, 2)
    return not (multiline_or_comb or aligned) and _can_generator_draw_value(
        widget, _type, acroform
    )


def _can_generator_draw_value(
    widget: DictionaryObject, _type: type, acroform: DictionaryObject | None
) -> bool:
    """
    Checks whether qpdf draws the value of a text field or dropdown as shown.

    Args:
        widget (DictionaryObject): The widget annotation, with the appearance
            qpdf generated.
        _type (type): The widget's middleware type, `Text` or `Dropdown`.
        acroform (DictionaryObject | None): The AcroForm dictionary, or None.

    Returns:
        bool: False for a missing font, a character the font's encoding
            doesn't have, or a dropdown whose selected option has another
            displayed text than the drawn text, and True otherwise.
    """
    encoding = _get_generator_encoding(widget, acroform)
    if encoding is None:
        return False
    value = resolve_entry(widget, V, None)
    if _type is Text and isinstance(value, StreamObject):
        value = decode_text_stream(value)
    if not isinstance(value, str):
        return True
    if _type is Dropdown:
        shown = _get_shown_text(widget, _type)
        value = value if shown is None else shown
        option = get_selected_option(widget)
        if option is not None and option.display != value:
            return False
    try:
        value.encode(encoding)
    except UnicodeEncodeError:
        return False

    return True


def _get_generator_encoding(
    widget: DictionaryObject, acroform: DictionaryObject | None
) -> str | None:
    """
    Gets the Python codec of the encoding qpdf drew a widget's value in.

    Follow the font from the start of the appearance through graphics state
    saves and restores. A `Tf` selects a font from the appearance or the
    AcroForm's default resources. A `gs` can set a font directly.

    qpdf encodes the value using the last `Tf` in the section, even if
    `Q` restores a different font. Without a `Tf` it uses ASCII. Only
    accept ASCII when the encoding and the active font disagree.

    Args:
        widget (DictionaryObject): The widget annotation, with the appearance
            qpdf generated.
        acroform (DictionaryObject | None): The AcroForm dictionary, or None.

    Returns:
        str | None: None without a text draw or a usable font, `cp1252` for
            `/WinAnsiEncoding`, `mac_roman` for `/MacRomanEncoding`, and
            `ascii` otherwise.
    """
    resources, content = _read_shown_appearance(widget)
    defaults = get_dictionary(acroform, DR) if acroform is not None else None
    active_codec = None
    qpdf_codec = "ascii"
    saved: list[str | None] = []
    for operator, operand in font_operations(content):
        if operator == b"Tj":
            return _get_drawn_codec(active_codec, qpdf_codec)
        if operator == b"q":
            saved.append(active_codec)
        elif operator == b"Q":
            active_codec = saved.pop() if saved else active_codec
        elif operator == b"BMC":
            qpdf_codec = "ascii"
        elif operator == b"Tf":
            active_codec = _font_codec(_find_font(resources, defaults, operand))
            qpdf_codec = active_codec or "ascii"
        else:
            active_codec = _get_state_codec(resources, operand, active_codec)
    return None


def _find_font(
    resources: DictionaryObject | None,
    defaults: DictionaryObject | None,
    operand: bytes,
) -> DictionaryObject | None:
    """
    Finds the font a `Tf` selects.

    Args:
        resources (DictionaryObject | None): The stream's resources.
        defaults (DictionaryObject | None): The AcroForm's default resources.
        operand (bytes): The font's name, as the stream has it.

    Returns:
        DictionaryObject | None: The font of the stream's resources, else of
            the default resources, or None if neither has it.
    """
    name = _resource_name(operand)
    font = _resource(resources, Font, name)
    return _resource(defaults, Font, name) if font is None else font


def _read_shown_appearance(
    widget: DictionaryObject,
) -> tuple[DictionaryObject | None, bytes]:
    """
    Reads the resources and content of the appearance a widget shows.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        tuple[DictionaryObject | None, bytes]: The appearance's resources,
            or None, and its decoded content, empty without an appearance.
    """
    stream = get_shown_appearance(widget)
    resources = get_dictionary(stream, Resources) if stream is not None else None
    return resources, stream.get_data() if stream is not None else b""


def _get_drawn_codec(active_codec: str | None, qpdf_codec: str) -> str | None:
    """
    Gets the codec of a value qpdf drew, from the fonts at its `Tj`.

    Args:
        active_codec (str | None): The codec of the font in use, or None
            without a usable font.
        qpdf_codec (str): The codec qpdf encoded the value in.

    Returns:
        str | None: None without a usable font, the codec when both agree,
            and `ascii` otherwise.
    """
    if active_codec is None:
        return None
    return qpdf_codec if active_codec == qpdf_codec else "ascii"


def _get_state_codec(
    resources: DictionaryObject | None, operand: bytes, active_codec: str | None
) -> str | None:
    """
    Gets the codec of the font in use after a `gs`.

    Args:
        resources (DictionaryObject | None): The stream's resources.
        operand (bytes): The name of the graphics state, as the stream has it.
        active_codec (str | None): The codec of the font in use before.

    Returns:
        str | None: The codec of the graphics state's font, as `_font_codec`
            gives it, or `active_codec` when the state sets no font.
    """
    state = _resource(resources, ExtGState, _resource_name(operand))
    if state is None or Font not in state:
        return active_codec
    pair = get_array(state, Font)
    size = pair[1].get_object() if len(pair) == 2 else None
    return _font_codec(
        pair[0].get_object() if isinstance(size, (NumberObject, FloatObject)) else None
    )


def _resource_name(operand: bytes) -> str:
    """
    Decodes a resource name from a content stream operand.

    Args:
        operand (bytes): The name, as the stream has it.

    Returns:
        str: The name, with `#` escapes resolved.
    """
    return NameObject.unnumber(operand).decode("utf-8", "surrogateescape")


def _font_codec(font: object) -> str | None:
    """
    Gets the codec for a font selected by `Tf` or `gs`.

    Args:
        font (object): The resolved font resource or graphics state font.

    Returns:
        str | None: None without a font dictionary, the known codec for
            WinAnsi or MacRoman, or ASCII for other encodings.
    """
    if not isinstance(font, DictionaryObject):
        return None
    return ENCODING_CODECS.get(str(get_entry(font, Encoding)), "ascii")


def _resource(
    resources: DictionaryObject | None, category: str, name: str
) -> DictionaryObject | None:
    """
    Looks up a dictionary in an appearance or form resource category.

    Args:
        resources (DictionaryObject | None): The stream's resources or
            the AcroForm's default resources.
        category (str): The resource category, `/Font` or `/ExtGState`.
        name (str): The decoded resource name.

    Returns:
        DictionaryObject | None: The named dictionary, or None if missing.
    """
    entries = get_dictionary(resources, category) if resources is not None else None
    return get_dictionary(entries, name) if entries is not None else None


def resolve_entry(
    widget: DictionaryObject, key: str, acroform: DictionaryObject | None
) -> object:
    """
    Resolves an inheritable entry, reading a `/Parent` cycle as no entry.

    Args:
        widget (DictionaryObject): The widget annotation.
        key (str): The entry to resolve, such as `/Q`.
        acroform (DictionaryObject | None): The AcroForm dictionary, or None
            for an entry without a document default.

    Returns:
        object: The resolved value, or None.
    """
    try:
        return resolve_inherited_entry(widget, key, acroform).value
    except ValueError:
        return None
