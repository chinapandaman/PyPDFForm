"""
Prepare PDF output and publish serialized PDFs to filesystem paths.

Preparation helpers manage appearance streams and the /NeedAppearances flag,
add the fields of page widget annotations to the AcroForm `/Fields` array, and
make widget appearances valid before `PdfWrapper.read()` returns the final
bytes.

For path output, `write_path()` writes serialized bytes to a sibling temporary
file and closes it before atomic replacement. It follows symlinks, preserves
existing permission bits, and cleans up failed temporary writes.
"""

import os
import stat
from contextlib import suppress
from tempfile import NamedTemporaryFile
from typing import cast

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    NumberObject,
    StreamObject,
)

from ..appearance.generation.fields import Position, generate_appearances
from ..backends.pypdf.adapter import (
    add_object,
    edit_pdf,
    field_writer,
    get_array,
    get_dictionary,
    get_entry,
    write_pdf,
)
from ..backends.pypdf.encryption import use_encryption
from ..core.cache import cached
from ..core.constants import COMB, ENCODING_CODECS, MULTILINE, PASSWORD
from ..core.errors import OutputOSError
from ..core.pdf_names import (
    AP,
    AS,
    DR,
    XFA,
    AcroForm,
    Annots,
    BBox,
    D,
    Encoding,
    ExtGState,
    Fields,
    Font,
    Form,
    N,
    Off,
    Q,
    R,
    Resources,
    Subtype,
    Type,
    V,
    XObject,
)
from ..model.widgets.checkbox import Checkbox
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.radio import Radio
from ..model.widgets.text import Text
from ..pdf.content_section import font_operations
from ..pdf.fields.graph import FieldGraph
from ..pdf.fields.inheritance import resolve_inherited_entry
from ..pdf.fields.inline import share_inline_objects
from ..pdf.fields.keys import get_widget_field
from ..pdf.fields.properties import get_field_rect, parse_alignment
from ..pdf.fields.types import check_field_flag, get_widget_type
from ..pdf.fields.values import (
    decode_text_stream,
    get_selected_option,
    get_shown_appearance,
    has_format_action,
    is_state_name,
)
from ..pdf.objects import is_appearance_dictionary

_FieldKey = tuple[int, int] | tuple[int]


def write_path(dest: str | bytes | os.PathLike, content: bytes) -> None:
    """
    Write serialized content to a sibling temporary file and replace its target.

    Symlinks are followed. Existing permission bits are copied before replacement;
    new files retain the temporary file's private permissions. Other file metadata
    and hard-link relationships are not preserved. Failures before replacement
    leave the destination's bytes unchanged and remove the temporary file.
    """
    path = os.path.realpath(os.fsdecode(dest))
    mode = None
    try:
        destination_stat = os.stat(path)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(destination_stat.st_mode):
            message = "The output destination must be a regular file."
            raise OutputOSError(message)
        mode = stat.S_IMODE(destination_stat.st_mode)

    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="wb", prefix=".pypdfform-", dir=os.path.dirname(path), delete=False
        ) as output:
            temporary_path = output.name
            if output.write(content) != len(content):
                message = "The temporary PDF write was incomplete."
                raise OutputOSError(message)

        if mode is not None:
            os.chmod(temporary_path, mode)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                try:
                    os.unlink(temporary_path)
                except PermissionError:
                    # Windows cannot unlink a temporary file made read-only above.
                    os.chmod(temporary_path, stat.S_IRUSR | stat.S_IWUSR)
                    os.unlink(temporary_path)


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


def _get_shown_texts(writer: PdfWriter) -> dict[Position, str | None]:
    """
    Reads displayed text by position, skipping password fields.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        dict[Position, str | None]: The text `_get_shown_text` reads for
            each widget, by its page's index and its index in the page's
            `/Annots`.
    """
    shown = {}
    for page_index, page in enumerate(writer.pages):
        for index, annot in enumerate(get_array(page, Annots)):
            widget = annot.get_object()
            if isinstance(widget, DictionaryObject):
                _type = get_widget_type(widget)
                # A password mask cannot be compared with the stored value.
                if _type is Text and check_field_flag(widget, PASSWORD):
                    continue
                if _type in (Text, Dropdown):
                    shown[(page_index, index)] = _get_shown_text(widget, _type)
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
    value = _resolve_entry(widget, V, None)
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
    aligned = parse_alignment(_resolve_entry(widget, Q, acroform)) in (1, 2)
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
    value = _resolve_entry(widget, V, None)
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


def _resolve_entry(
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


def sync_acroform_fields(
    pdf: bytes, encryption: bytes | None = None, keep_unchanged: bool = False
) -> bytes:
    """
    Adds the fields of page widget annotations to the AcroForm `/Fields` array.

    Operations such as creating fields, merging, and splitting pages add cloned
    widget annotations to pages without listing their fields in the catalog.
    This function lists the top-level field of every widget annotation on a
    page, in page order, followed by every other entry the `/Fields` array
    already had, in their original order. Entries are never removed, so fields
    without a widget on a page, such as hidden fields or fields of widget types
    PyPDFForm does not support, are preserved. Removing fields is left to
    explicit operations such as `remove_widgets_by_keys`. Page widgets and
    parents stored inline are first shared with the field tree by
    `share_inline_objects`, which `PdfWrapper` already applies when it loads a
    PDF. An AcroForm dictionary is created when necessary, and null entries
    are treated as absent. The appearance (`/AP`) of every page widget is
    made valid, as `_repair_appearance` describes, such as by removing the
    value string that earlier versions of PyPDFForm wrote. A checkbox left
    without an appearance gets its state from its own value, as
    `_repair_checkbox_state` describes. When no page has
    a widget annotation, the original PDF stream is returned unchanged to
    avoid an unnecessary rewrite.

    With `encryption`, the PDF is written encrypted that way, as
    `use_encryption` describes, also when no page has a widget annotation,
    unless `keep_unchanged` is True. Encrypting in this write, which
    `PdfWrapper.read()` does anyway, saves reading the whole output back in
    to encrypt it.

    Args:
        pdf (bytes): The PDF stream whose AcroForm fields should be updated.
            It isn't encrypted.
        encryption (bytes | None): The encryption to write the PDF with,
            from `get_encryption`, or None to write it without encryption.
            Defaults to None.
        keep_unchanged (bool): Whether to return `pdf` as it is when no page
            has a widget annotation, even with `encryption`. `PdfWrapper.read()`
            uses this for an encrypted template that nothing changed, which
            keeps its original bytes. Defaults to False.

    Returns:
        bytes: The PDF stream with an updated AcroForm `/Fields` array, or the
            original stream when no page has a widget annotation and there is
            no encryption, or `keep_unchanged` is True.
    """
    writer = field_writer(pdf)
    share_inline_objects(writer)
    fields = ArrayObject([])
    seen_fields: set[_FieldKey] = set()
    _repair_page_widgets(writer, fields, seen_fields)

    if seen_fields:
        _list_catalog_fields(writer.root_object, fields, seen_fields)
    elif encryption is None or keep_unchanged:
        return pdf

    if encryption is not None:
        use_encryption(writer, encryption)
    return write_pdf(writer)


def _repair_page_widgets(
    writer: PdfWriter, fields: ArrayObject, seen_fields: set[_FieldKey]
) -> None:
    """
    Repairs the page widgets of a writer and lists their top-level fields.

    Args:
        writer (PdfWriter): The writer, with inline references shared.
        fields (ArrayObject): The fields listed so far, extended in place.
        seen_fields (set[_FieldKey]): The keys of the listed fields, extended
            in place.
    """
    graph = FieldGraph.discover(writer)
    for occurrence in graph.widgets:
        widget = occurrence.widget.obj
        _repair_appearance(writer, widget)
        if AP not in widget and AS in widget:
            _repair_checkbox_state(widget)
        # Inline references were shared above. In a cycle the first
        # repeated field remains the catalog entry, as on earlier writes.
        last = graph.last_in_lineage(occurrence.widget)
        field = last if last.parent is None else graph.nodes[last.parent]
        _list_field(
            cast("IndirectObject", field.obj.indirect_reference), fields, seen_fields
        )


def _list_catalog_fields(
    root: DictionaryObject, fields: ArrayObject, seen_fields: set[_FieldKey]
) -> None:
    """
    Lists the other entries of the AcroForm `/Fields` array after the page fields.

    Args:
        root (DictionaryObject): The catalog, which gets an AcroForm dictionary
            when it has none.
        fields (ArrayObject): The fields of the page widgets, which become the
            new `/Fields` array.
        seen_fields (set[_FieldKey]): The keys of the listed fields.
    """
    acroform = get_dictionary(root, AcroForm)
    if acroform is None:
        acroform = DictionaryObject({})
        root[NameObject(AcroForm)] = acroform
    for field_ref in get_array(acroform, Fields):
        _list_field(field_ref, fields, seen_fields)
    acroform[NameObject(Fields)] = fields


def _list_field(
    field_ref: IndirectObject | DictionaryObject,
    fields: ArrayObject,
    seen_fields: set[_FieldKey],
) -> None:
    """
    Lists a field unless it is already listed.

    Args:
        field_ref (IndirectObject | DictionaryObject): A root reference or
            inline field.
        fields (ArrayObject): The fields listed so far, extended in place.
        seen_fields (set[_FieldKey]): The keys of the listed fields, extended
            in place.
    """
    field_key = _field_reference_key(field_ref)
    if field_key not in seen_fields:
        fields.append(field_ref)
        seen_fields.add(field_key)


def _repair_appearance(writer: PdfWriter, widget: DictionaryObject) -> None:
    """
    Makes the appearance (`/AP`) of a page widget valid.

    An appearance that isn't an appearance dictionary, such as the value
    string that earlier versions of PyPDFForm wrote or a stream, is removed
    (after recovering any checkbox state dictionary from a stream),
    and so is one whose normal appearance (`/N`) is missing or is neither a
    stream nor a dictionary or array of appearance states. When `/N` is a
    dictionary of states, each state must be a stream and the appearance
    state (`/AS`) must name one of them or `/Off`. Otherwise, a checkbox or
    radio button keeps its states, whose names are its export values, as
    `_repair_states` describes, and an `/AS` that names none of them is set to
    the state its value (`/V`) selects, as `_get_state_of_value` describes.
    The same applies when `/N` is an array, whose names PyPDFForm reads as
    states, if a dictionary of them reads and fills like it, as
    `_is_equivalent_array` describes; otherwise, the array is left as it is.
    Any other widget loses its appearance, including a button without an
    `/AS`, which PyPDFForm doesn't read as a checkbox or radio button. The
    rollover (`/R`) and down (`/D`) appearances lose their states that aren't
    streams, as `_get_stream_states` describes. PDF viewers draw a widget
    without an appearance from its value, and use the normal appearance in
    place of a missing rollover or down appearance.

    The repaired entries are new dictionaries in a new appearance dictionary
    of the widget, which shares the old one's appearance streams, so a
    dictionary that other annotations or entries share keeps its entries. The
    values and properties that PyPDFForm reads don't change.

    Args:
        writer (PdfWriter): The writer whose page holds the widget.
        widget (DictionaryObject): The page widget annotation.
    """
    if AP not in widget:
        return
    appearance = widget[AP].get_object()
    # A malformed stream can still hold the states that identify which
    # widget displays its parent's value. Salvage those without stream data.
    if (
        isinstance(appearance, StreamObject)
        and is_appearance_dictionary(get_entry(appearance, N))
        and get_widget_type(widget) is Checkbox
    ):
        appearance = DictionaryObject({NameObject(N): appearance.raw_get(N)})
        widget[NameObject(AP)] = appearance
    normal = get_entry(appearance, N) if is_appearance_dictionary(appearance) else None
    # pypdf's streams are dictionaries too, so a single appearance passes
    if not isinstance(normal, (DictionaryObject, ArrayObject)):
        del widget[AP]
        return

    changes: dict[str, DictionaryObject | None] = {}
    if not _repair_normal_states(writer, widget, normal, changes):
        del widget[AP]
        return

    # A valid normal appearance above requires an appearance dictionary.
    appearance = cast("DictionaryObject", appearance)
    for key in (R, D):
        entry = get_entry(appearance, key)
        if entry is not None and not _is_valid_states_entry(entry):
            changes[key] = _get_stream_states(entry)

    if changes:
        _replace_appearance(widget, appearance, changes)


def _repair_checkbox_state(widget: DictionaryObject) -> None:
    """
    Repairs an existing appearance state when a checkbox has no appearance.

    Without states to choose from, only the widget's own named value can
    identify its on state. An inherited value can belong to another widget.
    As with a dictionary of states, `/Off` is always a valid selection.

    Args:
        widget (DictionaryObject): A widget with `/AS` and no `/AP`.
    """
    value = get_entry(widget, V)
    state = get_entry(widget, AS)
    if (
        isinstance(value, NameObject)
        and not (isinstance(state, NameObject) and state in (Off, value))
        and get_widget_type(widget) is Checkbox
    ):
        widget[NameObject(AS)] = value


def _repair_normal_states(
    writer: PdfWriter,
    widget: DictionaryObject,
    normal: DictionaryObject | ArrayObject,
    changes: dict[str, DictionaryObject | None],
) -> bool:
    """
    Repairs the normal appearance of a widget when it doesn't select a state.

    The normal appearance needs repair when it is an array, or a dictionary
    of states that `/AS` doesn't select. Only a checkbox or radio button can
    keep it, as `_repair_button_states` describes, and an array only if
    `_is_equivalent_array` allows it.

    Args:
        writer (PdfWriter): The writer to add empty streams to.
        widget (DictionaryObject): The page widget annotation.
        normal (DictionaryObject | ArrayObject): Its normal appearance (`/N`).
        changes (dict[str, DictionaryObject | None]): The changed entries
            of its appearance dictionary, which gets a new `/N` when one is
            built.

    Returns:
        bool: False when the widget must lose its appearance, otherwise True.
    """
    if not isinstance(normal, ArrayObject) and (
        not is_appearance_dictionary(normal) or _selects_state(widget, normal)
    ):
        return True
    _type = get_widget_type(widget)
    if _type not in (Checkbox, Radio):
        return False
    if not isinstance(normal, ArrayObject) or _is_equivalent_array(
        widget, _type, normal
    ):
        _repair_button_states(writer, widget, _type, normal, changes)
    return True


def _repair_button_states(
    writer: PdfWriter,
    widget: DictionaryObject,
    _type: type,
    normal: DictionaryObject | ArrayObject,
    changes: dict[str, DictionaryObject | None],
) -> None:
    """
    Repairs the normal appearance states and appearance state of a button.

    Args:
        writer (PdfWriter): The writer to add empty streams to.
        widget (DictionaryObject): The checkbox or radio button widget.
        _type (type): Its middleware type, `Checkbox` or `Radio`.
        normal (DictionaryObject | ArrayObject): Its normal appearance
            (`/N`), which doesn't select a valid appearance.
        changes (dict[str, DictionaryObject | None]): The changed entries
            of its appearance dictionary, which gets a new `/N` when one is
            built.
    """
    if isinstance(normal, ArrayObject) or not _are_streams(normal):
        normal = changes[N] = _repair_states(writer, widget, normal)
    if not _selects_state(widget, normal):
        widget[NameObject(AS)] = _get_state_of_value(widget, _type, normal)


def _is_equivalent_array(
    widget: DictionaryObject, _type: type, states: ArrayObject
) -> bool:
    """
    Checks whether a dictionary of an array's states reads and fills like it.

    `get_radio_value`, `update_checkbox_value`, and `update_radio_value`
    use the array's elements that `is_state_name` accepts, as they are
    stored, without resolving an indirect reference, and a dictionary of the
    states has a name for each element, so every element must be one: a
    name, or a string that spells one, such as `(/b)`. Filling writes the first
    state other than `/Off`, whose position can change when qpdf sorts dictionary keys,
    so there must be at most one. `get_checkbox_value` reads an inherited
    value only from a dictionary of states, so a checkbox without a value of
    its own mustn't inherit a name, other than `/Off`, that the array lists.

    Args:
        widget (DictionaryObject): The checkbox or radio button widget.
        _type (type): Its middleware type, `Checkbox` or `Radio`.
        states (ArrayObject): Its normal appearance (`/N`), an array.

    Returns:
        bool: True when a dictionary of the array's states reads and fills
            like the array.
    """
    if not all(is_state_name(each) for each in states):
        return False
    names = {str(each) for each in states} - {Off}
    if len(names) > 1:
        return False
    if _type is Checkbox and get_entry(widget, V) is None:
        return _get_inherited_name(widget) not in names

    return True


def _get_inherited_name(widget: DictionaryObject) -> NameObject | None:
    """
    Gets the value a checkbox inherits, as `get_checkbox_value` reads it.

    `get_checkbox_value` reads an inherited value only when it is a name, and
    a `/Parent` cycle before a value is found reads as no value.

    Args:
        widget (DictionaryObject): The checkbox widget.

    Returns:
        NameObject | None: The inherited value when it is a name, or None.
    """
    inherited = _resolve_entry(widget, V, None)

    return inherited if isinstance(inherited, NameObject) else None


def _replace_appearance(
    widget: DictionaryObject,
    appearance: DictionaryObject,
    changes: dict[str, DictionaryObject | None],
) -> None:
    """
    Gives a widget a new appearance dictionary with changed entries.

    The new dictionary has the old one's other entries, sharing their objects,
    so the old one is unchanged for any annotation that shares it.

    Args:
        widget (DictionaryObject): The widget annotation.
        appearance (DictionaryObject): Its appearance dictionary (`/AP`).
        changes (dict[str, DictionaryObject | None]): The new value of
            each changed entry, or None for an entry to remove.
    """
    appearance = DictionaryObject(appearance.items())
    for key, value in changes.items():
        if value is None:
            del appearance[key]
        else:
            appearance[NameObject(key)] = value
    widget[NameObject(AP)] = appearance


def _is_valid_states_entry(entry: object) -> bool:
    """
    Checks whether a rollover or down appearance is valid.

    Args:
        entry (object): The resolved rollover (`/R`) or down (`/D`)
            appearance.

    Returns:
        bool: True for a stream or a dictionary of streams.
    """
    return isinstance(entry, StreamObject) or (
        is_appearance_dictionary(entry) and _are_streams(entry)
    )


def _are_streams(states: DictionaryObject) -> bool:
    """
    Checks whether every state of an appearance dictionary entry is a stream.

    Args:
        states (DictionaryObject): A dictionary of appearance states, such as
            a normal appearance (`/N`).

    Returns:
        bool: True when every state is a stream, including when there is none.
    """
    return all(isinstance(each.get_object(), StreamObject) for each in states.values())


def _selects_state(widget: DictionaryObject, states: DictionaryObject) -> bool:
    """
    Checks whether a widget's appearance state selects a valid appearance.

    Args:
        widget (DictionaryObject): The widget annotation.
        states (DictionaryObject): Its normal appearance (`/N`), a dictionary
            of appearance states.

    Returns:
        bool: True when every state is a stream and the appearance state
            (`/AS`) is a name for one of them or `/Off`.
    """
    state = get_entry(widget, AS)
    return (
        isinstance(state, NameObject)
        and (state == Off or state in states)
        and _are_streams(states)
    )


def _repair_states(
    writer: PdfWriter,
    widget: DictionaryObject,
    normal: DictionaryObject | ArrayObject,
) -> DictionaryObject:
    """
    Gets the states of a checkbox or radio button's normal appearance as streams.

    A dictionary's states keep their streams, and a state that isn't a stream
    gets an empty one, as `_create_empty_appearance` describes. Each element
    of an array, a name or a string that spells one, such as `(/b)`, as
    `_is_equivalent_array` requires, is a state with an empty stream.

    Args:
        writer (PdfWriter): The writer to add empty streams to.
        widget (DictionaryObject): The checkbox or radio button widget.
        normal (DictionaryObject | ArrayObject): Its normal appearance (`/N`).

    Returns:
        DictionaryObject: A new dictionary of the states, each a stream.
    """
    if isinstance(normal, ArrayObject):
        return DictionaryObject(
            {
                NameObject(state): _create_empty_appearance(writer, widget)
                for state in dict.fromkeys(normal)
            }
        )

    return DictionaryObject(
        {
            NameObject(state): (
                value
                if isinstance(value.get_object(), StreamObject)
                else _create_empty_appearance(writer, widget)
            )
            for state, value in normal.items()
        }
    )


def _get_state_of_value(
    widget: DictionaryObject, _type: type, states: DictionaryObject
) -> NameObject:
    """
    Gets the appearance state that a checkbox or radio button's value selects.

    The value (`/V`) is read and compared with the states as
    `get_checkbox_value` and `get_radio_value` do: a checkbox's own value, or
    else the name it inherits, and the value of the field a radio button
    belongs to, as `get_widget_field` describes. It selects the state other
    than `/Off` whose name has the same text, so a string such as `(/b)`
    selects `/b`. A `/Parent` cycle before a value is found reads as no value.

    Args:
        widget (DictionaryObject): The checkbox or radio button widget.
        _type (type): Its middleware type, `Checkbox` or `Radio`.
        states (DictionaryObject): Its normal appearance (`/N`), a dictionary
            of appearance states.

    Returns:
        NameObject: The state the value selects, or `/Off` when it selects
            none of the widget's states.
    """
    if _type is Radio:
        value = _resolve_entry(get_widget_field(widget), V, None)
    else:
        value = get_entry(widget, V)
        if value is None:
            value = _get_inherited_name(widget)

    return next(
        (NameObject(state) for state in states if state != Off and state == value),
        NameObject(Off),
    )


def _create_empty_appearance(
    writer: PdfWriter, widget: DictionaryObject
) -> IndirectObject:
    """
    Creates an appearance stream that draws nothing.

    Args:
        writer (PdfWriter): The writer to add the stream to.
        widget (DictionaryObject): The widget annotation the stream is for.

    Returns:
        IndirectObject: The new form XObject, whose bounding box (`/BBox`) has
            the width and height of the widget's `/Rect`.
    """
    _, _, width, height = get_field_rect(widget)
    stream = StreamObject()
    stream.update(
        {
            NameObject(Type): NameObject(XObject),
            NameObject(Subtype): NameObject(Form),
            NameObject(BBox): ArrayObject(
                FloatObject(each) for each in (0, 0, width, height)
            ),
        }
    )

    return add_object(writer, stream)


def _get_stream_states(entry: object) -> DictionaryObject | None:
    """
    Gets a rollover or down appearance without its states that aren't streams.

    Args:
        entry (object): The resolved rollover (`/R`) or down (`/D`)
            appearance, which is neither a stream nor a dictionary of streams.

    Returns:
        DictionaryObject | None: A new dictionary of its states that are
            streams, or None, which removes the entry, when it isn't a
            dictionary or none of its states is a stream.
    """
    if not is_appearance_dictionary(entry):
        return None
    states = DictionaryObject(
        (state, value)
        for state, value in entry.items()
        if isinstance(value.get_object(), StreamObject)
    )

    return states or None


def _field_reference_key(field_ref: IndirectObject | DictionaryObject) -> _FieldKey:
    """
    Returns a stable key for deduplicating root fields in one writer.

    Args:
        field_ref (IndirectObject | DictionaryObject): A root reference or inline field.

    Returns:
        _FieldKey: Object number and generation, or the inline object's identity.
    """
    field_object = field_ref.get_object()
    indirect_reference = getattr(field_object, "indirect_reference", field_ref)
    if isinstance(indirect_reference, IndirectObject):
        return indirect_reference.idnum, indirect_reference.generation
    return (id(field_object),)
