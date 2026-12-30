"""
Read the widgets of a PDF form: build each field's widget with its properties,
such as its value, font, and choices, and read where its widgets are, how many
there are, which hold a signature, and the types of keys that `inspect`'s
schema and data use.
"""

from collections import defaultdict
from collections.abc import Sequence
from copy import deepcopy
from typing import Literal, overload

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject

from ..backends.pypdf.adapter import read_pdf, reading_pdf
from ..core.cache import cached
from ..core.constants import COMB, MULTILINE, READ_ONLY, REQUIRED
from ..core.errors import field_label, naming_field
from ..model.widgets import WidgetType
from ..model.widgets.checkbox import Checkbox
from ..model.widgets.dropdown import Dropdown
from ..model.widgets.radio import Radio
from ..model.widgets.text import Text
from ..pdf.fields.graph import FieldGraph
from ..pdf.fields.properties import (
    get_dropdown_choices,
    get_field_hidden,
    get_field_rect,
    get_field_tooltip,
    get_text_field_alignment,
    get_text_field_max_length,
    get_text_field_style,
)
from ..pdf.fields.signatures import find_signed_fields
from ..pdf.fields.types import check_field_flag, get_widget_type
from ..pdf.fields.values import (
    get_checkbox_value,
    get_dropdown_value,
    get_on_state,
    get_radio_value,
    get_text_value,
    record_pdf_value,
)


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

    # the lists that the first option stored, since reading the properties
    # gives copies
    for name, value in zip(("x", "y", "width", "height"), field_rect, strict=True):
        radio.__dict__[name].append(value)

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


@reading_pdf()
def get_signed_keys(pdf_stream: bytes, use_full_widget_name: bool) -> set[str | None]:
    """
    Gets the keys that give access to a field holding a signature.

    A key gives access to the last widget with it, as `build_widgets`
    describes. The key holds a signature when that widget or the field it
    belongs to does, as `find_signed_fields` finds them, such as a signature
    field whose value is a signature.

    Args:
        pdf_stream (bytes): The PDF, which isn't empty: the one the widgets
            were built from, such as a wrapper's stream as loaded.
        use_full_widget_name (bool): Whether the keys are full names.

    Returns:
        set[str | None]: The keys whose field holds a signature.
    """
    holds: dict[str | None, bool] = {}
    with read_pdf(pdf_stream) as reader:
        graph = FieldGraph.discover(reader)
        signed = set(find_signed_fields(graph))
        for occurrence in graph.widgets:
            node = occurrence.widget
            if get_widget_type(node.obj) is not None:
                key = node.full_key if use_full_widget_name else node.short_key
                holds[key] = node in signed or occurrence.field in signed

    return {key for key, signature in holds.items() if signature}


def count_widget_occurrences(template: bytes) -> dict[str | None, int]:
    """
    Counts the widgets of each key, as renaming by index counts them.

    The annotations are counted in page order by their short key, as
    `rename._apply_widget_key_updates` does, so only annotations that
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
