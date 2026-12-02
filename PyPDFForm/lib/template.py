# -*- coding: utf-8 -*-
"""
Module for handling PDF form templates.

This module provides functionalities to read and update document metadata, set
document-level actions, and extract, build, and update widgets in PDF form
templates. It leverages the pypdf library for PDF manipulation and defines
specific patterns for identifying and constructing different types of widgets.
"""

from collections import defaultdict
from copy import deepcopy
from functools import lru_cache
from io import BytesIO
from typing import Dict, List, Optional, Sequence, Tuple, cast

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    TextStringObject,
)

from .annotations import AnnotationTypes, LinkAnnotation
from .constants import (
    COMB,
    JS,
    MULTILINE,
    READ_ONLY,
    REQUIRED,
    AcroForm,
    Annots,
    Dest,
    JavaScript,
    OpenAction,
    S,
    Title,
)
from .errors import (
    InvalidInputValueError,
    PyPDFFormError,
    field_label,
    name_field,
    naming_field,
)
from .middleware import WIDGET_TYPES
from .middleware.checkbox import Checkbox
from .middleware.dropdown import Dropdown
from .middleware.radio import Radio
from .middleware.text import Text
from .patterns import (
    check_field_flag,
    get_checkbox_value,
    get_dropdown_choices,
    get_dropdown_value,
    get_field_hidden,
    get_field_rect,
    get_field_tooltip,
    get_on_state,
    get_radio_value,
    get_text_field_alignment,
    get_text_field_max_length,
    get_text_field_style,
    get_text_value,
    get_widget_field,
    get_widget_key,
    get_widget_type,
    record_pdf_value,
    update_annotation_name,
)
from .utils import get_dictionary


def get_metadata(pdf: bytes) -> dict:
    """
    Retrieves the metadata of a PDF.

    Args:
        pdf (bytes): The PDF stream to extract metadata from.

    Returns:
        dict: A dictionary containing the PDF's metadata.
    """
    result = {}
    if pdf:
        reader = PdfReader(BytesIO(pdf))
        result = reader.metadata or {}

    return result


def get_title(pdf: bytes) -> str | None:
    """
    Retrieves the title from a PDF's document metadata.

    Args:
        pdf (bytes): The PDF stream from which to retrieve the title.

    Returns:
        str | None: The document title, or None when no title is present.
    """
    return get_metadata(pdf).get(Title)


def get_on_open_javascript(pdf: bytes) -> str | None:
    """
    Retrieves the JavaScript configured to run when a PDF is opened.

    Only a document-catalog `/OpenAction` whose action type is JavaScript is
    returned.

    Args:
        pdf (bytes): The PDF stream to inspect for a document-open action.

    Returns:
        str | None: The JavaScript source, or None when the stream is empty or
            does not contain a JavaScript document-open action.
    """
    result = None
    if pdf:
        reader = PdfReader(BytesIO(pdf))
        root_object = reader.root_object
        if OpenAction in root_object and root_object[OpenAction].get(S) == JavaScript:
            result = root_object[OpenAction].get(JS)

    return result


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
    writer = PdfWriter(BytesIO(pdf))
    _metadata = writer.metadata or {}
    _metadata.update(metadata)
    writer.add_metadata(_metadata)

    with BytesIO() as f:
        writer.write(f)
        f.seek(0)
        return f.read()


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
    writer = PdfWriter(BytesIO(pdf))

    open_action = DictionaryObject()
    open_action[NameObject(S)] = NameObject(JavaScript)
    open_action[NameObject(JS)] = TextStringObject(script)

    writer._root_object.update({NameObject(OpenAction): open_action})  # type: ignore # noqa: SLF001 # # pylint: disable=W0212

    with BytesIO() as f:
        writer.write(f)
        f.seek(0)
        return f.read()


def build_widgets(
    pdf_stream: bytes,
    use_full_widget_name: bool,
) -> Dict[str, WIDGET_TYPES]:
    """
    Builds an independent dictionary of widgets from a PDF stream.

    Widget discovery and construction are cached internally, then deep-copied
    before returning so callers can safely mutate widget attributes without
    changing cached objects or widgets returned by other calls.

    Args:
        pdf_stream (bytes): The PDF stream to parse.
        use_full_widget_name (bool): Whether to use the full widget name
            (including parent names) as the widget key.

    Returns:
        Dict[str, WIDGET_TYPES]: A dictionary of widgets, where keys are widget
            keys and values are widget objects.
    """
    widgets, _ = _build_widget_cache(pdf_stream, use_full_widget_name)
    return deepcopy(widgets)


@lru_cache(maxsize=8)
def _build_widget_cache(
    pdf_stream: bytes,
    use_full_widget_name: bool,
) -> Tuple[Dict[str, WIDGET_TYPES], Dict[str, Dict[type, None]]]:
    """
    Builds and caches reusable widget objects from a PDF stream.

    The cached widgets must be treated as prototypes only. Use `build_widgets`
    to get independent copies that are safe to mutate. An error raised while
    reading a widget names its field, as `naming_field` describes. The types
    of the widgets of each key are recorded too, for `get_key_types`, since a
    key gives access only to its last widget.

    Args:
        pdf_stream (bytes): The PDF stream to parse.
        use_full_widget_name (bool): Whether to use the full widget name
            (including parent names) as the widget key.

    Returns:
        Tuple[Dict[str, WIDGET_TYPES], Dict[str, Dict[type, None]]]: Cached
            widget prototypes keyed by widget name, and the types of the
            widgets of each key, as `get_key_types` describes them.
    """
    results = {}
    radios = {}
    types: Dict[str, Dict[type, None]] = defaultdict(dict)
    reader = PdfReader(BytesIO(pdf_stream))
    acroform = get_dictionary(reader.root_object, AcroForm)

    for page_num, page in enumerate(reader.pages, start=1):
        for index, (widget, annot) in enumerate(
            _get_widget_annotations(page, use_full_widget_name)
        ):
            key = get_widget_key(annot, use_full_widget_name)
            # the type isn't known until the widget is read
            with naming_field(field_label(key)):
                _process_widget(widget, key, page_num, results, radios, acroform, index)
            # the widget just read, or the radio group it is an option of
            types[key][type(results[key])] = None

    return results, dict(types)


def get_widget_positions(
    pdf_stream: bytes, use_full_widget_name: bool = False
) -> Dict[str, tuple]:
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
        Dict[str, tuple]: The `(page number, index)` of each key's widget.
    """
    if not pdf_stream:
        return {}

    widgets, _ = _build_widget_cache(pdf_stream, use_full_widget_name)
    return {key: widget.__dict__["_position"] for key, widget in widgets.items()}


def get_keyed_widgets(
    pages: Sequence, use_full_widget_name: bool
) -> List[Tuple[tuple, str]]:
    """
    Gets the keys of the widgets of a PDF's pages, with their positions.

    The positions are the ones `get_widget_positions` gives.

    Args:
        pages (Sequence): The pages, such as a `PdfWriter`'s.
        use_full_widget_name (bool): Whether the keys are full names.

    Returns:
        List[Tuple[tuple, str]]: The `(page number, index)` and key of each
            widget, in page order.
    """
    return [
        ((page_number, index), get_widget_key(annot, use_full_widget_name))
        for page_number, page in enumerate(pages, start=1)
        for index, (_, annot) in enumerate(
            _get_widget_annotations(page, use_full_widget_name)
        )
    ]


def _process_widget(
    widget: dict,
    key: str,
    page_number: int,
    results: Dict[str, WIDGET_TYPES],
    radios: Dict[str, Radio],
    acroform: Optional[DictionaryObject],
    index: int,
) -> None:
    """
    Processes a single widget and adds it to the results dictionary.

    Common geometry and flags are populated for every recognized widget. Text,
    checkbox, dropdown, and radio widgets then get type-specific state. Radio
    annotations that share a key are aggregated into one middleware object with
    per-option geometry and a selected option index. A widget replaces an
    earlier one with its key, so the key gives access to the last one.

    Args:
        widget (dict): The widget dictionary from the PDF.
        key (str): The widget's key, computed from the PDF's own annotation,
            as `get_widget_key` requires.
        page_number (int): The 1-indexed page number the widget appears on.
        results (Dict[str, WIDGET_TYPES]): The dictionary of widgets being built.
        radios (Dict[str, Radio]): The radio groups being built, by key, kept
            when a widget of another type replaces them in `results`.
        acroform (Optional[DictionaryObject]): The AcroForm dictionary, whose
            default appearance text fields and dropdowns can inherit.
        index (int): The index of the widget among the widgets on its page.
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

        if type(_widget) is Checkbox:
            _widget.read_value(get_checkbox_value(widget))

        if isinstance(_widget, Dropdown):
            _populate_dropdown_properties(widget, _widget)

        # the value the PDF holds, which filling doesn't write again
        record_pdf_value(_widget)

        if isinstance(_widget, Radio):
            _handle_radio_widget(widget, key, _widget, radios)
            results[key] = radios[key]
        else:
            results[key] = _widget


def _populate_common_properties(
    widget: dict, page_number: int, _widget: WIDGET_TYPES
) -> None:
    """
    Populates common properties for a widget.

    Properties are written directly to ``__dict__`` so extracting existing PDF
    state does not queue update hooks on the middleware object.

    Args:
        widget (dict): The widget dictionary from the PDF.
        page_number (int): The 1-indexed page number the widget appears on.
        _widget (WIDGET_TYPES): The widget object to populate.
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
    widget: dict, _widget: Text | Dropdown, acroform: Optional[DictionaryObject]
) -> None:
    """
    Populates the font, font size, and font color of a text field or dropdown.

    They are read from the default appearance that a change to them edits, as
    `get_text_field_style` describes, and assigned directly so loading
    existing PDF state does not trigger write hooks.

    Args:
        widget (dict): The widget dictionary from the PDF.
        _widget (Text | Dropdown): The widget object to populate.
        acroform (Optional[DictionaryObject]): The AcroForm dictionary.
    """
    style = get_text_field_style(widget, acroform)
    _widget.__dict__["font"] = style.font
    _widget.__dict__["font_size"] = style.font_size
    _widget.__dict__["font_color"] = style.font_color


def _populate_text_properties(widget: dict, _widget: Text) -> None:
    """
    Populates properties specific to text widgets.

    This includes text flags, alignment, maximum length, and current value. The
    attributes are assigned directly where needed so loading existing PDF state
    does not trigger write hooks.

    Args:
        widget (dict): The widget dictionary from the PDF.
        _widget (Text): The text widget object to populate.
    """
    _widget.__dict__["comb"] = check_field_flag(widget, COMB)
    _widget.__dict__["alignment"] = get_text_field_alignment(widget)
    _widget.__dict__["multiline"] = check_field_flag(widget, MULTILINE)
    _widget.__dict__["max_length"] = get_text_field_max_length(widget)
    get_text_value(widget, _widget)


def _populate_dropdown_properties(widget: dict, _widget: Dropdown) -> None:
    """
    Populates properties specific to dropdown widgets.

    Dropdown choices are assigned directly before reading the selected value so
    the value can be normalized to an option index without queuing update hooks.

    Args:
        widget (dict): The widget dictionary from the PDF.
        _widget (Dropdown): The dropdown widget object to populate.
    """
    # actually used for filling value
    # doesn't trigger hook
    _widget.__dict__["choices"] = get_dropdown_choices(widget)
    get_dropdown_value(widget, _widget)


def _handle_radio_widget(
    widget: dict, key: str, _widget: Radio, radios: Dict[str, Radio]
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
        widget (dict): The widget dictionary from the PDF.
        key (str): The widget key.
        _widget (Radio): The radio widget object.
        radios (Dict[str, Radio]): The radio groups being built, by key.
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


def get_widgets_by_page(pdf: bytes) -> Dict[int, List[dict]]:
    """
    Retrieves widgets from a PDF stream, organized by page number.

    This function parses a PDF stream and extracts recognized widget annotations
    present on each page. It returns a dictionary for every page in the document;
    pages without recognized widgets are mapped to empty lists.

    Args:
        pdf (bytes): The PDF stream to parse.

    Returns:
        Dict[int, List[dict]]: A dictionary where keys are page numbers (1-indexed)
            and values are lists of widget dictionaries.
    """
    pdf_file = PdfReader(BytesIO(pdf))

    result = {}

    for i, page in enumerate(pdf_file.pages):
        result[i + 1] = _get_widgets_on_page(page)

    return result


def _get_widgets_on_page(page) -> List[dict]:
    """
    Retrieves widgets from a single PDF page.

    Page annotations are dereferenced and copied into plain dictionaries before
    they are filtered against the supported widget patterns.

    Args:
        page: The PDF page object.

    Returns:
        List[dict]: A list of widget dictionaries found on the page.
    """
    return [widget for widget, _ in _get_widget_annotations(page)]


def _get_widget_annotations(
    page, use_full_widget_name: bool = False
) -> List[Tuple[dict, DictionaryObject]]:
    """
    Retrieves the widgets of a single PDF page with their annotations.

    Each widget is a plain dictionary copied from the page annotation, as
    `_get_widgets_on_page` returns it, and is paired with the annotation
    itself, which is the PDF's own object that `get_widget_key` requires. An
    error raised while reading an annotation's type, such as for flags (`/Ff`)
    that aren't a number, names its field by its key.

    Args:
        page: The PDF page object.
        use_full_widget_name (bool): Whether a field is named by its full key
            in errors. Defaults to False.

    Returns:
        List[Tuple[dict, DictionaryObject]]: The widget dictionaries found on
            the page, each with its annotation.
    """
    annotations = page.annotations
    result = []
    if annotations:
        for reference in annotations:
            annot = reference.get_object()
            widget = dict(annot)
            try:
                found = _is_widget(widget)
            except PyPDFFormError as error:
                key = get_widget_key(annot, use_full_widget_name)
                name_field(error, field_label(key))
                raise
            if found:
                result.append((widget, annot))
    return result


def _is_widget(widget: dict) -> bool:
    """
    Checks if a dictionary represents a valid widget.

    A widget is considered valid when `get_widget_type` finds its type.

    Args:
        widget (dict): The dictionary to check.

    Returns:
        bool: True if the dictionary represents a widget, False otherwise.
    """
    return get_widget_type(widget) is not None


def construct_widget(widget: dict, key: str) -> WIDGET_TYPES | None:
    """
    Constructs a widget object based on the widget dictionary and key.

    This function determines the type of widget with `get_widget_type` and
    constructs the corresponding middleware widget object using the supplied
    key as its name.

    Args:
        widget (dict): The widget dictionary to construct the object from.
        key (str): The key of the widget.

    Returns:
        WIDGET_TYPES | None: The constructed widget object, or None
            if the widget type is not recognized.
    """
    _type = get_widget_type(widget)
    return _type(key) if _type is not None else None


def _group_annotations_by_page(
    annotations: List[AnnotationTypes],
) -> Dict[int, List[AnnotationTypes]]:
    """
    Groups annotations by their page number.

    Args:
        annotations (List[AnnotationTypes]): A list of annotation objects.

    Returns:
        Dict[int, List[AnnotationTypes]]: A dictionary where keys are page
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
    page_references: List[IndirectObject],
) -> dict:
    """
    Builds the PDF dictionary of an annotation for a target PDF.

    A link to an internal page gets a destination that refers to the target
    page in `page_references`.

    Args:
        annotation (AnnotationTypes): The annotation object to build.
        page_references (List[IndirectObject]): References to the pages of the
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
    annotations: List[AnnotationTypes],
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
        annotations (List[AnnotationTypes]): A list of annotation objects to be
            added to the PDF.

    Returns:
        bytes: The updated PDF stream with the added annotations.
    """
    writer = PdfWriter(BytesIO(template))
    page_references = [page.indirect_reference for page in writer.pages]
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
            page[NameObject(Annots)] += page_annotations
        else:
            page[NameObject(Annots)] = page_annotations

    with BytesIO() as f:
        writer.write(f)
        f.seek(0)
        return f.read()


def count_widget_occurrences(template: bytes) -> Dict[str, int]:
    """
    Counts the widgets of each key, as renaming by index counts them.

    The annotations are counted in page order by their short key, as
    `_apply_widget_key_updates` does, so only annotations that
    `get_widget_type` reads as widgets count.

    Args:
        template (bytes): The PDF.

    Returns:
        Dict[str, int]: The number of widgets with each key.
    """
    result: Dict[str, int] = defaultdict(int)
    for page in PdfReader(BytesIO(template)).pages:
        for annot in page.get(Annots, []):
            annot = cast(DictionaryObject, annot.get_object())
            if get_widget_type(annot) is not None:
                result[get_widget_key(annot, False)] += 1

    return dict(result)


def get_key_types(
    pdf_stream: bytes, use_full_widget_name: bool
) -> Dict[str, Dict[type, None]]:
    """
    Gets the types of the widgets of each key, in page order.

    A key can give access to fields of different types, but only to the one
    that comes last in the PDF, as `build_widgets` describes, so creating or
    renaming a field checks that its key covers fields of one type. The types
    are recorded when the widgets are built, so a PDF whose widgets were
    built isn't read again.

    Args:
        pdf_stream (bytes): The PDF, which isn't empty.
        use_full_widget_name (bool): Whether the keys are full names.

    Returns:
        Dict[str, Dict[type, None]]: The middleware types of the widgets with
            each key, such as `Text`, as the keys of a dictionary, in the
            order a widget of each type first comes in the PDF. They are
            copies, which callers can change.
    """
    _, types = _build_widget_cache(pdf_stream, use_full_widget_name)
    return {key: dict(kinds) for key, kinds in types.items()}


def update_widget_keys(
    template: bytes,
    widgets: Dict[str, WIDGET_TYPES],
    old_keys: List[str],
    new_keys: List[str],
    indices: List[int],
    supersedes: List[bool],
) -> Tuple[bytes, List[Tuple[str, str, type]]]:
    """
    Updates the keys of widgets in a PDF template.

    This function updates queued widget names in a PDF template based on
    parallel lists of old keys, new keys, occurrence indices, and whether
    each update supersedes others. Non-radio widgets use `indices` to
    disambiguate duplicate field names, so each widget of a key can be given
    its own new key. Radio widgets update every option of the radio group, as
    `_apply_widget_key_updates` describes.

    Args:
        template (bytes): The PDF template to update.
        widgets (Dict[str, WIDGET_TYPES]): A dictionary of widgets in the template.
        old_keys (List[str]): A list of the old widget keys to be replaced.
        new_keys (List[str]): A list of the new widget keys to replace the old keys.
        indices (List[int]): A list of indices to handle the case where multiple widgets have the same name.
        supersedes (List[bool]): Whether each update replaces the other
            updates of the field it renames, as `_resolve_field_renames`
            describes.

    Returns:
        Tuple[bytes, List[Tuple[str, str, type]]]: The updated PDF template as
            a byte stream, and the renames made, as `_apply_widget_key_updates`
            gives them.

    Raises:
        InvalidInputError: If widgets of one field would be given different
            new keys, as `_apply_widget_key_updates` describes. It is also a
            `ValueError`.
    """
    out = PdfWriter(BytesIO(template))

    renamed = _apply_widget_key_updates(
        out, widgets, old_keys, new_keys, indices, supersedes
    )

    with BytesIO() as f:
        out.write(f)
        f.seek(0)
        return f.read(), renamed


def _apply_widget_key_updates(
    writer: PdfWriter,
    widgets: Dict[str, WIDGET_TYPES],
    old_keys: List[str],
    new_keys: List[str],
    indices: List[int],
    supersedes: List[bool],
) -> List[Tuple[str, str, type]]:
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
    kids of a named field, must get the same new key, unless an update that
    supersedes others renames the field, as `_resolve_field_renames`
    describes.
    Every annotation is matched by its key before any name is written, so a
    field whose name a widget's rename already changed, such as the parent of
    a radio group's options, is renamed once, and fields can swap their keys.

    Args:
        writer (PdfWriter): The PDF writer object.
        widgets (Dict[str, WIDGET_TYPES]): A dictionary of widgets in the template.
        old_keys (List[str]): The old widget keys to replace.
        new_keys (List[str]): The new widget keys to apply.
        indices (List[int]): Widget occurrence indices for duplicate field names.
        supersedes (List[bool]): Whether each update replaces the other
            updates of the field it renames.

    Returns:
        List[Tuple[str, str, type]]: The old key, the new key, and the
            middleware type of the widgets renamed, for each update that
            renames widgets, in the order the updates were queued. The type
            can differ from the type of the widget the old key gives access to.

    Raises:
        InvalidInputError: If updates of different indices of a key that
            don't supersede others give widgets of one field different new
            keys. Nothing is written. It is also a `ValueError`.
    """
    updates: Dict[str, Dict[Optional[int], int]] = {}
    for i, old_key in enumerate(old_keys):
        # a radio group renames all its options, whatever the index
        index = None if isinstance(widgets.get(old_key), Radio) else indices[i]
        updates.setdefault(old_key, {})[index] = i
    trackers = {}
    renames = []

    for page in writer.pages:
        for annot in page.get(Annots, []):
            annot = cast(DictionaryObject, annot.get_object())
            key = get_widget_key(annot.get_object(), False)
            if key not in updates:
                continue

            # a note with the same /T is no widget, so it isn't an occurrence
            kind = get_widget_type(annot)
            if kind is None:
                continue

            widget = widgets.get(key)
            if widget is not None:
                trackers[key] = trackers.get(key, -1) + 1
                index = trackers[key]
                if isinstance(widget, Radio):
                    # only the group's options, not a field of another type
                    if kind is not type(widget):
                        continue
                    index = None
                elif index not in updates[key]:
                    continue

                renames.append((annot, updates[key][index], index, kind))

    renames = _resolve_field_renames(renames, old_keys, new_keys, supersedes)

    # written once every key is read, since widgets can share the field whose
    # name is written, such as a radio group's options
    for annot, update, _, _ in renames:
        update_annotation_name(annot, new_keys[update])

    kinds = {update: kind for _, update, _, kind in renames}
    return [(old_keys[i], new_keys[i], kinds[i]) for i in sorted(kinds)]


def _resolve_field_renames(
    renames: List[Tuple[DictionaryObject, int, Optional[int], type]],
    old_keys: List[str],
    new_keys: List[str],
    supersedes: List[bool],
) -> List[Tuple[DictionaryObject, int, Optional[int], type]]:
    """
    Resolves the renames of each field to one new key.

    A name is written to the widget's field, as `update_annotation_name`
    does, so when updates of different indices select widgets of one field,
    such as the kids of a named field, only one of their new keys could be
    kept. A field has one key, so such updates are of the same old key. The
    last update queued that supersedes others, such as a collision rename of
    `PdfWrapper.__add__`, replaces the other updates of the field it renames.
    The other updates of a field must give it one new key.

    Args:
        renames (List[Tuple[DictionaryObject, int, Optional[int], type]]):
            The widget, the position of its update in the queue, its
            occurrence index, which is None for a radio group's option, and
            its middleware type, for each widget matched, in page order.
        old_keys (List[str]): The old widget keys of the queued updates.
        new_keys (List[str]): The new widget keys of the queued updates.
        supersedes (List[bool]): Whether each queued update replaces the
            other updates of the field it renames.

    Returns:
        List[Tuple[DictionaryObject, int, Optional[int], type]]: The renames
            to make, as `renames` gives them.

    Raises:
        InvalidInputError: If updates that don't supersede others give
            widgets of one field different new keys. It is also a
            `ValueError`.
    """
    by_field: Dict[int, list] = {}
    for rename in renames:
        # dictionaries are recognized by identity, as `get_widget_key` does
        by_field.setdefault(id(get_widget_field(rename[0])), []).append(rename)

    resolved = []
    for field_renames in by_field.values():
        superseding = [each[1] for each in field_renames if supersedes[each[1]]]
        if superseding:
            # found once, since each option of a radio group adds its update
            last = max(superseding)
            field_renames = [each for each in field_renames if each[1] == last]

        _, first, first_index, _ = field_renames[0]
        for _, update, index, kind in field_renames:
            if new_keys[first] != new_keys[update]:
                msg = (
                    f"{kind.__name__} field '{old_keys[update]}' has widgets "
                    f"{first_index} and {index} in one field, so "
                    "update_widget_key argument 'new_key' can't be both "
                    f"'{new_keys[first]}' and '{new_keys[update]}'."
                )
                raise InvalidInputValueError(msg)
        resolved.extend(field_renames)

    return resolved
