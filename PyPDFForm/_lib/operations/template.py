"""
Module for handling PDF form templates.

This module provides functionalities to read and update document metadata, set
document-level actions, and extract, build, and update widgets in PDF form
templates. It leverages the pypdf library for PDF manipulation and defines
specific patterns for identifying and constructing different types of widgets.
"""

from collections import defaultdict
from collections.abc import Sequence
from copy import deepcopy
from typing import (
    Literal,
    NamedTuple,
    cast,
    overload,
)

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    StreamObject,
    TextStringObject,
)

from ..backends.pypdf.adapter import (
    edit_pdf,
    get_dictionary,
    get_entry,
    read_pdf,
    reading_pdf,
    write_pdf,
)
from ..core.cache import cached
from ..core.constants import COMB, MULTILINE, READ_ONLY, REQUIRED
from ..core.errors import (
    InvalidInputValueError,
    field_label,
    naming_field,
)
from ..core.pdf_names import JS, Annots, Dest, JavaScript, OpenAction, S, Title
from ..model.annotations import AnnotationTypes, LinkAnnotation
from ..model.widgets import WidgetType
from ..model.widgets.checkbox import Checkbox
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.radio import Radio
from ..model.widgets.text import Text
from ..pdf.fields.actions import keep_action_targets
from ..pdf.fields.graph import FieldGraph
from ..pdf.fields.keys import get_widget_field, get_widget_key, update_annotation_name
from ..pdf.fields.properties import (
    get_dropdown_choices,
    get_field_hidden,
    get_field_rect,
    get_field_tooltip,
    get_text_field_alignment,
    get_text_field_max_length,
    get_text_field_style,
)
from ..pdf.fields.types import check_field_flag, get_widget_type
from ..pdf.fields.values import (
    decode_text_stream,
    get_checkbox_value,
    get_dropdown_value,
    get_on_state,
    get_radio_value,
    get_text_value,
    record_pdf_value,
)


def get_title(pdf: bytes) -> str | None:
    """
    Retrieves the title from a PDF's document metadata.

    Args:
        pdf (bytes): The PDF stream from which to retrieve the title.

    Returns:
        str | None: The document title, or None when no title is present.
    """
    return read_title(read_pdf(pdf)) if pdf else None


@reading_pdf()
def read_title(reader: PdfReader) -> str | None:
    """
    Reads the title from the document metadata of a PDF that is already read.

    Args:
        reader (PdfReader): The PDF.

    Returns:
        str | None: The document title, or None when no title is present. A
            title stored as another object is read as the text it refers to.
    """
    title = (reader.metadata or {}).get(Title)
    return str(title) if title is not None else None


@reading_pdf()
def get_on_open_javascript(pdf: bytes) -> str | None:
    """
    Retrieves the JavaScript configured to run when a PDF is opened.

    Reads the script from a text string or text stream in a JavaScript
    `/OpenAction`, resolving indirect references.

    Args:
        pdf (bytes): The PDF stream to inspect for a document-open action.

    Returns:
        str | None: The script, or None if absent or unreadable.
    """
    if not pdf:
        return None
    action = get_dictionary(read_pdf(pdf).root_object, OpenAction)
    if action is None or get_entry(action, S) != JavaScript:
        return None

    script = get_entry(action, JS)
    if isinstance(script, StreamObject):
        script = decode_text_stream(script)
    return script if isinstance(script, TextStringObject) else None


def set_metadata(pdf: bytes, metadata: dict) -> bytes:
    """
    Merges metadata into a PDF's existing document metadata.

    Existing entries are retained unless the supplied mapping contains the
    same key, in which case the supplied value replaces the existing value.

    Args:
        pdf (bytes): The PDF stream whose metadata should be updated.
        metadata (dict): Metadata entries to add or replace.

    Returns:
        bytes: The PDF stream containing the merged metadata.
    """
    writer = edit_pdf(pdf)
    _metadata = writer.metadata or {}
    _metadata.update(metadata)
    writer.add_metadata(_metadata)

    return write_pdf(writer)


def set_title(pdf: bytes, title: str) -> bytes:
    """
    Sets a PDF's document title while preserving its other metadata.

    Args:
        pdf (bytes): The PDF stream whose title should be set.
        title (str): The document title to store in the PDF metadata.

    Returns:
        bytes: The PDF stream containing the updated title.
    """
    return set_metadata(pdf, {Title: title})


def set_on_open_javascript(pdf: bytes, script: str) -> bytes:
    """
    Sets a PDF's document-open action to execute JavaScript.

    The script is written to the document catalog as a JavaScript
    `/OpenAction`, replacing any existing document-open action. An action is
    written even when `script` is empty.

    Args:
        pdf (bytes): The PDF stream whose document-open action should be set.
        script (str): JavaScript to execute when the PDF is opened.

    Returns:
        bytes: The PDF stream containing the JavaScript `/OpenAction`.
    """
    writer = edit_pdf(pdf)

    open_action = DictionaryObject()
    open_action[NameObject(S)] = NameObject(JavaScript)
    open_action[NameObject(JS)] = TextStringObject(script)

    writer.root_object.update({NameObject(OpenAction): open_action})

    return write_pdf(writer)


def build_widgets(
    pdf_stream: bytes | PdfWriter,
    use_full_widget_name: bool,
) -> dict[str | None, WidgetType]:
    """
    Builds an independent dictionary of widgets from a PDF stream.

    Widget prototypes can be reused while caching is enabled. Each call on bytes
    returns a deep copy so callers can change widget attributes without
    changing the prototypes or widgets returned by other calls.

    Args:
        pdf_stream (bytes | PdfWriter): Stored bytes or an uncached working writer.
        use_full_widget_name (bool): Whether to use the full widget name
            (including parent names) as the widget key.

    Returns:
        dict[str | None, WidgetType]: A dictionary of widgets, where keys are widget
            keys and values are widget objects.
    """
    if isinstance(pdf_stream, PdfWriter):
        widgets, _ = _inspect_widgets(
            FieldGraph.discover(pdf_stream), use_full_widget_name
        )
        return widgets

    widgets, _ = _build_widget_cache(pdf_stream, use_full_widget_name)
    return deepcopy(widgets)


_WidgetCache = tuple[dict[str | None, WidgetType], dict[str | None, dict[type, None]]]


@cached
@reading_pdf()
def _build_widget_cache(
    pdf_stream: bytes,
    use_full_widget_name: bool,
) -> _WidgetCache:
    """
    Builds reusable widget prototypes from the graph of the supplied PDF.

    Every caller with the same bytes and naming mode can share these
    prototypes. Treat them as read-only. Use `build_widgets` for copies
    that can be changed.

    Args:
        pdf_stream (bytes): The PDF stream to inspect.
        use_full_widget_name (bool): Whether to use full names as keys.

    Returns:
        _WidgetCache: The widget prototypes and all supported types for each key.
    """
    with read_pdf(pdf_stream) as reader:
        return _inspect_widgets(FieldGraph.discover(reader), use_full_widget_name)


def _inspect_widgets(graph: FieldGraph, use_full_widget_name: bool) -> _WidgetCache:
    """
    Builds middleware prototypes and the types seen for each key.

    Positions count only supported widgets on each page. The graph also
    includes unsupported widgets and indexes among all annotations.

    Args:
        graph (FieldGraph): The graph of the PDF being inspected.
        use_full_widget_name (bool): Whether to use full names as keys.

    Returns:
        _WidgetCache: The widget exposed by each key and the types seen for
            that key in order of first occurrence.
    """
    results = {}
    radios = {}
    types: dict[str | None, dict[type, None]] = defaultdict(dict)
    indices: dict[int, int] = defaultdict(int)
    for occurrence in graph.widgets:
        node = occurrence.widget
        key = node.full_key if use_full_widget_name else node.short_key
        page = occurrence.page
        with naming_field(field_label(key)):
            widget = _process_widget(
                node.obj, key, page, radios, graph.acroform, indices[page]
            )
        if widget is not None:
            results[key] = widget
            types[key][type(widget)] = None
            indices[page] += 1

    return results, dict(types)


def get_widget_positions(
    pdf_stream: bytes, use_full_widget_name: bool = False
) -> dict[str | None, tuple[int, int]]:
    """
    Gets where the widget that each key gives access to is in a PDF.

    The position is the page number and the index of the widget among the
    widgets on that page, which renaming doesn't change. For a radio group, it
    is the position of its first option.

    Args:
        pdf_stream (bytes): The PDF stream to parse.
        use_full_widget_name (bool): Whether the keys are full names.
            Defaults to False.

    Returns:
        dict[str | None, tuple[int, int]]: The `(page number, index)` of each key's widget.
    """
    if not pdf_stream:
        return {}

    widgets, _ = _build_widget_cache(pdf_stream, use_full_widget_name)
    return {key: widget.__dict__["_position"] for key, widget in widgets.items()}


@overload
def get_keyed_widgets(
    graph: FieldGraph, use_full_widget_name: Literal[True]
) -> Sequence[tuple[tuple[int, int], str]]: ...


@overload
def get_keyed_widgets(
    graph: FieldGraph, use_full_widget_name: bool
) -> Sequence[tuple[tuple[int, int], str | None]]: ...


def get_keyed_widgets(
    graph: FieldGraph, use_full_widget_name: bool
) -> Sequence[tuple[tuple[int, int], str | None]]:
    """
    Gets the keys of the widgets of a PDF's pages, with their positions.

    The positions are the ones `get_widget_positions` gives.

    Args:
        graph (FieldGraph): The graph of the PDF being merged.
        use_full_widget_name (bool): Whether the keys are full names.

    Returns:
        Sequence[tuple[tuple[int, int], str | None]]: The `(page number, index)` and key of each
            widget, in page order.
    """
    result = []
    indices: dict[int, int] = defaultdict(int)
    for occurrence in graph.widgets:
        node = occurrence.widget
        key = node.full_key if use_full_widget_name else node.short_key
        with naming_field(field_label(key)):
            if get_widget_type(node.obj) is not None:
                page = occurrence.page
                result.append(((page, indices[page]), key))
                indices[page] += 1
    return result


def _process_widget(
    widget: DictionaryObject,
    key: str | None,
    page_number: int,
    radios: dict[str | None, Radio],
    acroform: DictionaryObject | None,
    index: int,
) -> WidgetType | None:
    """
    Reads a supported widget or returns None for an unsupported type.

    Common geometry and flags are populated for every recognized widget. Text,
    checkbox, dropdown, and radio widgets then get type-specific state. Radio
    annotations that share a key are aggregated into one middleware object with
    per-option geometry and a selected option index. A widget replaces an
    earlier one with its key, so the key gives access to the last one.

    Args:
        widget (DictionaryObject): The widget dictionary from the PDF.
        key (str | None): The widget's key, computed from the PDF's own annotation,
            as `get_widget_key` requires.
        page_number (int): The 1-indexed page number the widget appears on.
        radios (dict[str | None, Radio]): The radio groups being built, by key, kept
            when a widget of another type replaces them in the public view.
        acroform (DictionaryObject | None): The AcroForm dictionary, whose
            default appearance text fields and dropdowns can inherit.
        index (int): The index of the widget among the widgets on its page.

    Returns:
        WidgetType | None: The widget, the shared group from `radios` for
            a radio option, or None for an unsupported type.
    """
    _widget = construct_widget(widget, key)
    if _widget is not None:
        # which widget the key gives access to, as `get_widget_positions` reads it
        _widget.__dict__["_position"] = (page_number, index)
        _populate_common_properties(widget, page_number, _widget)

        if isinstance(_widget, (Text, Dropdown)):
            _populate_style_properties(widget, _widget, acroform)

        if isinstance(_widget, Text):
            _populate_text_properties(widget, _widget)

        if isinstance(_widget, Checkbox) and not isinstance(_widget, Radio):
            _widget.read_value(get_checkbox_value(widget))

        if isinstance(_widget, Dropdown):
            _populate_dropdown_properties(widget, _widget)

        # the value the PDF holds, which filling doesn't write again
        record_pdf_value(_widget)

        if isinstance(_widget, Radio):
            _handle_radio_widget(widget, key, _widget, radios)
            return radios[key]
    return _widget


def _populate_common_properties(
    widget: DictionaryObject, page_number: int, _widget: WidgetType
) -> None:
    """
    Populates common properties for a widget.

    Properties are written directly to ``__dict__`` so extracting existing PDF
    state does not queue update hooks on the middleware object.

    Args:
        widget (DictionaryObject): The widget dictionary from the PDF.
        page_number (int): The 1-indexed page number the widget appears on.
        _widget (WidgetType): The widget object to populate.
    """
    # widget property extractions don't trigger hooks in this function
    _widget.__dict__["page_number"] = page_number
    _widget.__dict__["tooltip"] = get_field_tooltip(widget)
    _widget.__dict__["readonly"] = check_field_flag(widget, READ_ONLY)
    _widget.__dict__["required"] = check_field_flag(widget, REQUIRED)
    _widget.__dict__["hidden"] = get_field_hidden(widget)

    (
        _widget.__dict__["x"],
        _widget.__dict__["y"],
        _widget.__dict__["width"],
        _widget.__dict__["height"],
    ) = get_field_rect(widget)


def _populate_style_properties(
    widget: DictionaryObject,
    _widget: Text | Dropdown,
    acroform: DictionaryObject | None,
) -> None:
    """
    Populates the font, font size, and font color of a text field or dropdown.

    They are read from the default appearance that a change to them edits, as
    `get_text_field_style` describes, and assigned directly so loading
    existing PDF state does not trigger write hooks.

    Args:
        widget (DictionaryObject): The widget dictionary from the PDF.
        _widget (Text | Dropdown): The widget object to populate.
        acroform (DictionaryObject | None): The AcroForm dictionary.
    """
    style = get_text_field_style(widget, acroform)
    _widget.__dict__["font"] = style.font
    _widget.__dict__["font_size"] = style.font_size
    _widget.__dict__["font_color"] = style.font_color


def _populate_text_properties(widget: DictionaryObject, _widget: Text) -> None:
    """
    Populates properties specific to text widgets.

    This includes text flags, alignment, maximum length, and current value. The
    attributes are assigned directly where needed so loading existing PDF state
    does not trigger write hooks.

    Args:
        widget (DictionaryObject): The widget dictionary from the PDF.
        _widget (Text): The text widget object to populate.
    """
    _widget.__dict__["comb"] = check_field_flag(widget, COMB)
    _widget.__dict__["alignment"] = get_text_field_alignment(widget)
    _widget.__dict__["multiline"] = check_field_flag(widget, MULTILINE)
    _widget.__dict__["max_length"] = get_text_field_max_length(widget)
    get_text_value(widget, _widget)


def _populate_dropdown_properties(widget: DictionaryObject, _widget: Dropdown) -> None:
    """
    Populates properties specific to dropdown widgets.

    Dropdown choices are assigned directly before reading the selected value so
    the value can be normalized to an option index without queuing update hooks.

    Args:
        widget (DictionaryObject): The widget dictionary from the PDF.
        _widget (Dropdown): The dropdown widget object to populate.
    """
    # actually used for filling value
    # doesn't trigger hook
    _widget.__dict__["choices"] = get_dropdown_choices(widget)
    get_dropdown_value(widget, _widget)


def _handle_radio_widget(
    widget: DictionaryObject,
    key: str | None,
    _widget: Radio,
    radios: dict[str | None, Radio],
) -> None:
    """
    Handles the logic for radio widgets, including aggregating multiple options.

    Each radio annotation contributes one option to a shared `Radio` object. The
    method stores per-option rectangles as lists, increments the option count for
    schema generation, records the option as one that can't be selected when
    its normal appearance has no on state, as `get_on_state` describes, and
    records the selected option index when the annotation is currently
    selected. The group is kept by key apart from the other
    widgets, so options separated by a widget of another type with the same
    key, such as a checkbox with the same short name, stay in one group.

    Args:
        widget (DictionaryObject): The widget dictionary from the PDF.
        key (str | None): The widget key.
        _widget (Radio): The radio widget object.
        radios (dict[str | None, Radio]): The radio groups being built, by key.
    """
    field_rect = get_field_rect(widget)

    if key not in radios:
        _widget.__dict__["x"] = []
        _widget.__dict__["y"] = []
        _widget.__dict__["width"] = []
        _widget.__dict__["height"] = []
        radios[key] = _widget

    radio = radios[key]
    # for schema
    radio.number_of_options += 1
    if get_on_state(widget) is None:
        radio.unselectable_options.append(radio.number_of_options - 1)

    if isinstance(radio.x, list):
        radio.x.append(field_rect[0])
    if isinstance(radio.y, list):
        radio.y.append(field_rect[1])
    if isinstance(radio.width, list):
        radio.__dict__["width"].append(field_rect[2])
    if isinstance(radio.height, list):
        radio.__dict__["height"].append(field_rect[3])

    if get_radio_value(widget):
        radio.read_value(radio.number_of_options - 1)


def get_widgets_by_page(pdf: bytes) -> dict[int, list[dict]]:
    """
    Retrieves widgets from a PDF stream, organized by page number.

    This function parses a PDF stream and extracts recognized widget annotations
    present on each page. It returns a dictionary for every page in the document;
    pages without recognized widgets are mapped to empty lists.

    Args:
        pdf (bytes): The PDF stream to parse.

    Returns:
        dict[int, list[dict]]: A dictionary where keys are page numbers (1-indexed)
            and values are lists of widget dictionaries.
    """
    pdf_file = read_pdf(pdf)

    result: dict[int, list[dict]] = {i: [] for i in range(1, len(pdf_file.pages) + 1)}
    for occurrence in FieldGraph.discover(pdf_file).widgets:
        node = occurrence.widget
        with naming_field(field_label(node.short_key)):
            if get_widget_type(node.obj) is not None:
                result[occurrence.page].append(dict(node.obj))
    return result


def construct_widget(widget: DictionaryObject, key: str | None) -> WidgetType | None:
    """
    Constructs a widget object based on the widget dictionary and key.

    This function determines the type of widget with `get_widget_type` and
    constructs the corresponding middleware widget object using the supplied
    key as its name.

    Args:
        widget (DictionaryObject): The widget dictionary to construct the object from.
        key (str | None): The key of the widget.

    Returns:
        WidgetType | None: The constructed widget object, or None
            if the widget type is not recognized.
    """
    _type = get_widget_type(widget)
    return _type(key) if _type is not None else None


def _group_annotations_by_page(
    annotations: list[AnnotationTypes],
) -> dict[int, list[AnnotationTypes]]:
    """
    Groups annotations by their page number.

    Args:
        annotations (list[AnnotationTypes]): A list of annotation objects.

    Returns:
        dict[int, list[AnnotationTypes]]: A dictionary where keys are page
            numbers and values are lists of annotations for that page.
    """
    result = {}
    for annotation in annotations:
        if annotation.page_number not in result:
            result[annotation.page_number] = []
        result[annotation.page_number].append(annotation)
    return result


def _get_annotation_properties(
    annotation: AnnotationTypes,
    page_references: list[IndirectObject],
) -> dict:
    """
    Builds the PDF dictionary of an annotation for a target PDF.

    A link to an internal page gets a destination that refers to the target
    page in `page_references`.

    Args:
        annotation (AnnotationTypes): The annotation object to build.
        page_references (list[IndirectObject]): References to the pages of the
            target PDF, in page order.

    Returns:
        dict: The PDF dictionary of the annotation.
    """
    result = annotation.get_specific_properties()
    if isinstance(annotation, LinkAnnotation):
        destination = annotation.get_destination(page_references)
        if destination is not None:
            result[NameObject(Dest)] = destination
    return result


def create_annotations(
    template: bytes,
    annotations: list[AnnotationTypes],
) -> bytes:
    """
    Creates and adds annotations to a PDF template.

    This function takes a PDF template and a list of annotation objects, builds
    their PDF dictionaries, and appends them to the `/Annots` array for each
    target page. Existing annotations are preserved, and annotation page numbers
    are 1-based. Links to internal pages refer to the target page objects, and
    every annotation is built before any page changes. The annotations' pages,
    including the pages links point to, are pages of the PDF, which `annotate`
    checks before calling this.

    Args:
        template (bytes): The PDF template to add annotations to.
        annotations (list[AnnotationTypes]): A list of annotation objects to be
            added to the PDF.

    Returns:
        bytes: The updated PDF stream with the added annotations.
    """
    writer = edit_pdf(template)
    # Pages in the cloned writer already have indirect references.
    page_references = [
        cast("IndirectObject", page.indirect_reference) for page in writer.pages
    ]
    annotations_by_page = {
        page_num: [
            _get_annotation_properties(annotation, page_references)
            for annotation in page_annotations
        ]
        for page_num, page_annotations in _group_annotations_by_page(
            annotations
        ).items()
    }

    for i, page in enumerate(writer.pages):
        page_num = i + 1
        if page_num not in annotations_by_page:
            continue

        page_annotations = ArrayObject(annotations_by_page[page_num])
        if Annots in page:
            existing = cast("ArrayObject", page[Annots])
            existing += page_annotations
            page[NameObject(Annots)] = existing
        else:
            page[NameObject(Annots)] = page_annotations

    return write_pdf(writer)


def count_widget_occurrences(template: bytes) -> dict[str | None, int]:
    """
    Counts the widgets of each key, as renaming by index counts them.

    The annotations are counted in page order by their short key, as
    `_apply_widget_key_updates` does, so only annotations that
    `get_widget_type` reads as widgets count.

    Args:
        template (bytes): The PDF.

    Returns:
        dict[str | None, int]: The number of widgets with each key.
    """
    result: dict[str | None, int] = defaultdict(int)
    for occurrence in FieldGraph.from_stream(template).widgets:
        node = occurrence.widget
        if get_widget_type(node.obj) is not None:
            result[node.short_key] += 1

    return dict(result)


def get_key_types(
    pdf_stream: bytes, use_full_widget_name: bool
) -> dict[str | None, dict[type, None]]:
    """
    Gets the types of the widgets of each key, in page order.

    A key can give access to fields of different types, but only to the one
    that comes last in the PDF, as `build_widgets` describes, so creating or
    renaming a field checks that its key covers fields of one type. The types
    are recorded when the widgets are built. While that result is cached,
    this lookup reuses it without reading the PDF again.

    Args:
        pdf_stream (bytes): The PDF, which isn't empty.
        use_full_widget_name (bool): Whether the keys are full names.

    Returns:
        dict[str | None, dict[type, None]]: The middleware types of the widgets with
            each key, such as `Text`, as the keys of a dictionary, in the
            order a widget of each type first comes in the PDF. They are
            copies, which callers can change.
    """
    _, types = _build_widget_cache(pdf_stream, use_full_widget_name)
    return {key: dict(kinds) for key, kinds in types.items()}


class KeyUpdate(NamedTuple):
    """
    A rename queued by `PdfWrapper.update_widget_key`, made by `update_widget_keys`.

    Attributes:
        old_key (str): The key of the widget to rename.
        new_key (str): Its new key.
        widget_index (int): Which widget with the key to rename, counted as
            `count_widget_occurrences` counts them. A radio group ignores it.
    """

    old_key: str
    new_key: str
    widget_index: int


class _Rename(NamedTuple):
    """
    A widget that a queued rename matches.

    Attributes:
        annot (DictionaryObject): The widget.
        position (int): The position of its rename in the queue.
        update (KeyUpdate): Its rename.
        widget_index (int | None): Its occurrence index among the widgets
            with its key, or None for a radio group's option.
        kind (type): Its middleware type.
    """

    annot: DictionaryObject
    position: int
    update: KeyUpdate
    widget_index: int | None
    kind: type


def update_widget_keys(
    template: bytes,
    widgets: dict[str | None, WidgetType],
    updates: list[KeyUpdate],
) -> tuple[bytes, list[tuple[str, str, type]]]:
    """
    Updates the keys of widgets in a PDF template.

    This function makes the queued renames of widgets in a PDF template.
    Non-radio widgets use the occurrence index to disambiguate duplicate
    field names, so each widget of a key can be given its own new key. Radio
    widgets update every option of the radio group, as
    `_apply_widget_key_updates` describes. Form actions that name a renamed
    field get its new name, as `keep_action_targets` describes.

    Args:
        template (bytes): The PDF template to update.
        widgets (dict[str | None, WidgetType]): A dictionary of widgets in the template.
        updates (list[KeyUpdate]): The queued renames, in the order they
            were queued.

    Returns:
        tuple[bytes, list[tuple[str, str, type]]]: The updated PDF template as
            a byte stream, and the renames made, as `_apply_widget_key_updates`
            gives them.

    Raises:
        InvalidInputError: If widgets of one field would be given different
            new keys, as `_apply_widget_key_updates` describes. It is also a
            `ValueError`.
    """
    out = edit_pdf(template)

    with keep_action_targets(out, FieldGraph.discover(out)):
        renamed = _apply_widget_key_updates(out, widgets, updates)

    return write_pdf(out), renamed


def _apply_widget_key_updates(
    writer: PdfWriter,
    widgets: dict[str | None, WidgetType],
    updates: list[KeyUpdate],
) -> list[tuple[str, str, type]]:
    """
    Applies queued widget key updates to matching annotations.

    The update queue is converted into a lookup keyed by old widget name and
    occurrence index, so each widget of a key can be renamed, and the last
    update queued for a key and index is applied. A radio group ignores the
    index, so the last update queued for its key is applied. Each annotation
    is then checked against that lookup as pages are traversed.
    Only annotations that `get_widget_type` reads as widgets, as
    `build_widgets` does, are renamed or counted, so another annotation with
    the same `/T`, such as a note, keeps its title.
    Non-radio widgets honor the requested occurrence index, counted among
    every widget with the key, as `count_widget_occurrences` counts them, so
    the widget renamed can be of another type than the one the key gives
    access to. When the key gives access to a radio group, every option of
    the group is renamed, but a field of another type with the key, such as a
    checkbox with the short name of the group, keeps it, as for filling.
    A name is written to the widget's field, as `update_annotation_name`
    does, so widgets of one field that different indices select, such as the
    kids of a named field, must get the same new key, as
    `_check_one_key_per_field` describes.
    Every annotation is matched by its key before any name is written, so a
    field whose name a widget's rename already changed, such as the parent of
    a radio group's options, is renamed once, and fields can swap their keys.

    Args:
        writer (PdfWriter): The PDF writer object.
        widgets (dict[str | None, WidgetType]): A dictionary of widgets in the template.
        updates (list[KeyUpdate]): The queued renames, in the order they
            were queued.

    Returns:
        list[tuple[str, str, type]]: The old key, the new key, and the
            middleware type of the widgets renamed, for each update that
            renames widgets, in the order the updates were queued. The type
            can differ from the type of the widget the old key gives access to.

    Raises:
        InvalidInputError: If updates of different indices of a key give
            widgets of one field different new keys. Nothing is written. It
            is also a `ValueError`.
    """
    lookup: dict[str, dict[int | None, int]] = {}
    for position, update in enumerate(updates):
        # a radio group renames all its options, whatever the index
        index = (
            None
            if isinstance(widgets.get(update.old_key), Radio)
            else update.widget_index
        )
        lookup.setdefault(update.old_key, {})[index] = position
    renames = _find_renames(writer, widgets, updates, lookup)
    _check_one_key_per_field(renames)

    # written once every key is read, since widgets can share the field whose
    # name is written, such as a radio group's options
    for rename in renames:
        update_annotation_name(rename.annot, rename.update.new_key)

    kinds = {rename.position: rename.kind for rename in renames}
    return [(updates[i].old_key, updates[i].new_key, kinds[i]) for i in sorted(kinds)]


def _find_renames(
    writer: PdfWriter,
    widgets: dict[str | None, WidgetType],
    updates: list[KeyUpdate],
    lookup: dict[str, dict[int | None, int]],
) -> list[_Rename]:
    """
    Matches the widgets of a PDF with queued renames, in page order.

    Args:
        writer (PdfWriter): The PDF writer object.
        widgets (dict[str | None, WidgetType]): A dictionary of widgets in the template.
        updates (list[KeyUpdate]): The queued renames, in the order they
            were queued.
        lookup (dict[str, dict[int | None, int]]): The position of the
            last rename queued for each old key and occurrence index, with
            None for a radio group.

    Returns:
        list[_Rename]: The widgets that renames match, as
            `_apply_widget_key_updates` describes.
    """
    trackers = {}
    renames = []
    for page in writer.pages:
        for annot in page.get(Annots, []):
            annot = cast("DictionaryObject", annot.get_object())
            key = get_widget_key(annot, False)
            if key not in lookup:
                continue

            # a note with the same /T is no widget, so it isn't an occurrence
            kind = get_widget_type(annot)
            widget = widgets.get(key)
            if kind is None or widget is None:
                continue

            trackers[key] = trackers.get(key, -1) + 1
            rename = _match_rename(kind, widget, trackers[key], lookup[key])
            if rename is not None:
                position, index = rename
                renames.append(_Rename(annot, position, updates[position], index, kind))
    return renames


def _match_rename(
    kind: type,
    widget: WidgetType,
    index: int,
    positions: dict[int | None, int],
) -> tuple[int, int | None] | None:
    """
    Matches a widget with the rename queued for its key and occurrence index.

    Args:
        kind (type): The middleware type of the widget annotation.
        widget (WidgetType): The widget its key gives access to.
        index (int): The annotation's occurrence index among the widgets
            with its key.
        positions (dict[int | None, int]): The position of the last rename
            queued for its key, by occurrence index, with None for a radio
            group.

    Returns:
        tuple[int, int | None] | None: The rename's position and the
            index it was queued for, or None when no rename matches.
    """
    if isinstance(widget, Radio):
        # only the group's options, not a field of another type
        if kind is not Radio:
            return None
        return positions[None], None
    if index not in positions:
        return None
    return positions[index], index


def _check_one_key_per_field(renames: list[_Rename]) -> None:
    """
    Checks that the renames of each field give it one new key.

    A name is written to the widget's field, as `update_annotation_name`
    does, so when updates of different indices select widgets of one field,
    such as the kids of a named field, only one of their new keys could be
    kept. A field has one key, so such updates are of the same old key.

    Args:
        renames (list[_Rename]): The widgets matched, in page order.

    Raises:
        InvalidInputError: If updates give widgets of one field different new
            keys. It is also a `ValueError`.
    """
    by_field: dict[int, _Rename] = {}
    for rename in renames:
        # dictionaries are recognized by identity, as `get_widget_key` does
        field = id(get_widget_field(rename.annot))
        first = by_field.setdefault(field, rename)
        if rename.update.new_key != first.update.new_key:
            msg = (
                f"{rename.kind.__name__} field '{rename.update.old_key}' has "
                f"widgets {first.widget_index} and {rename.widget_index} in "
                "one field, so update_widget_key argument 'new_key' can't "
                f"be both '{first.update.new_key}' and '{rename.update.new_key}'."
            )
            raise InvalidInputValueError(msg)
