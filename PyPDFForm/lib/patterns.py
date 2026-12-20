# -*- coding: utf-8 -*-
# pyright: reportAttributeAccessIssue=error
"""
This module defines patterns and utility functions for interacting with PDF form fields.

It includes patterns for identifying different types of widgets (e.g., text fields,
checkboxes, radio buttons, dropdowns, images, and signatures) based on their
properties in the PDF's annotation dictionary. It also provides utility functions
for updating these widgets, and resolves the entries that a field inherits from
its ancestors and the AcroForm, such as its default appearance and flags.
"""

from collections.abc import Mapping
from contextlib import suppress
from typing import (
    TYPE_CHECKING,
    Any,
    List,
    Literal,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
    cast,
    overload,
)

from pypdf.errors import DependencyError, PdfReadError
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
    StreamObject,
    TextStringObject,
    create_string_object,
)

from .constants import (
    AA,
    AP,
    AS,
    DA,
    DV,
    FT,
    HIDDEN,
    IMAGE_IMPORT_JAVASCRIPT,
    JS,
    KEY_I,
    PASSWORD,
    PUSHBUTTON,
    RADIO,
    TU,
    A,
    Btn,
    Ch,
    DecodeParms,
    F,
    Ff,
    Filter,
    K,
    Kids,
    Length,
    MaxLen,
    N,
    Off,
    Opt,
    Parent,
    Q,
    Rect,
    Sig,
    Subtype,
    T,
    Tx,
    V,
    Widget,
    Yes,
)
from .content_section import empty_variable_text
from .default_appearance import TextStyle, read_default_appearance
from .errors import UnsupportedFeatureValueError
from .middleware.checkbox import Checkbox
from .middleware.dropdown import Dropdown, DropdownOption
from .middleware.image import Image
from .middleware.radio import Radio
from .middleware.rules import Choice
from .middleware.signature import Signature
from .middleware.text import Text
from .pypdf_adapter import add_object, get_array, get_dictionary, get_entry
from .utils import find_pattern_match, has_name, is_appearance_dictionary

if TYPE_CHECKING:
    from pypdf import PdfWriter

# an image field is a pushbutton, so it is found by the action that imports
# its image before its field type is read
IMAGE_PATTERN = {A: {JS: IMAGE_IMPORT_JAVASCRIPT}}

# the middleware type of each field type (/FT), except buttons, which
# _get_button_type tells apart
FIELD_TYPES = ((Sig, Signature), (Tx, Text), (Ch, Dropdown))


@overload
def get_widget_key(
    widget: DictionaryObject, use_full_widget_name: Literal[True]
) -> str: ...


@overload
def get_widget_key(
    widget: Mapping[str, PdfObject], use_full_widget_name: bool
) -> str | None: ...


def get_widget_key(
    widget: Mapping[str, PdfObject], use_full_widget_name: bool
) -> str | None:
    """
    Extracts the widget key from a widget dictionary.

    The short key is the widget's name (`/T`), or its parent's when the widget
    has none. If `use_full_widget_name` is True, it constructs the full widget
    name by joining the names along the widget's `/Parent` chain with dots,
    outermost first, while handling child annotations that inherit the parent
    name. The chain ends at a parent without a name, at a parent with the same
    name as its child, and before a dictionary is reached a second time, the
    widget included, so each field in a `/Parent` cycle is named once and a
    widget without a name gets its field's key. Dictionaries are recognized by
    identity, so full names require the PDF's own annotation. A
    null name is absent, as `has_name` describes.

    Args:
        widget (Mapping[str, PdfObject]): The widget dictionary.
        use_full_widget_name (bool): Whether to use the full widget name
            (including parent names) as the widget key.

    Returns:
        str | None: The extracted widget key. Without full names, it is None when
            neither the widget nor its parent has a name.
    """
    key = get_entry(widget, T)
    parent = get_dictionary(widget, Parent)
    if not use_full_widget_name:
        if not key and parent is not None:
            key = get_entry(parent, T)
        # None when neither has a name
        return str(key) if key else None

    names = []
    seen = {id(widget)}
    while (
        parent is not None
        and id(parent) not in seen
        and has_name(parent)
        and get_entry(parent, T) != key  # sejda case
    ):
        if key is not None:
            names.append(str(key))
        seen.add(id(parent))
        key = get_entry(parent, T)
        parent = get_dictionary(parent, Parent)

    names.append(str(key) if key else "")
    return ".".join(reversed(names))


def get_widget_field(annot: DictionaryObject) -> DictionaryObject:
    """
    Gets the field that a widget belongs to, the widget's own field, which
    holds its value (`/V`), name (`/T`), tooltip (`/TU`), and the inherited
    entries changed for it, as `resolve_inherited_entry` describes.

    It is the widget's parent when the widget has no name, as `has_name`
    describes, and its `/Parent` is a dictionary, even when that parent has
    no name either. Otherwise it is the widget itself, which is merged with
    its field, so a null `/Parent`, or one that isn't a dictionary, is
    absent. Fields above the widget's own field can be shared, so writes
    stop at its own field. If a malformed parent mixes unnamed widgets and
    named fields in `/Kids`, the named fields can inherit a value written
    to that parent for an unnamed widget.

    Args:
        annot (DictionaryObject): The widget annotation dictionary.

    Returns:
        DictionaryObject: The parent field or the widget.
    """
    parent = get_dictionary(annot, Parent)
    return parent if parent is not None and not has_name(annot) else annot


def _get_states(annot: DictionaryObject) -> list:
    """
    Gets the appearance states of a checkbox or radio button, as stored.

    They are the keys of its normal appearance (`/N`) when it is a dictionary
    of states, or the elements of `/N` when it is an array. A widget without
    an appearance dictionary (`/AP`), or whose `/N` is missing, a stream, or
    any other object, has none. An `/AP` that is a stream isn't an appearance
    dictionary, even when it has an `/N` entry. Filling ignores those states.
    When writing an untouched checkbox, `_repair_appearance` can recover
    the states that identify its inherited value.

    Args:
        annot (DictionaryObject): The checkbox or radio button annotation.

    Returns:
        list: The states, which can include `/Off`.
    """
    appearance = get_dictionary(annot, AP)
    if not is_appearance_dictionary(appearance):
        return []
    normal = get_entry(appearance, N)
    if isinstance(normal, ArrayObject) or is_appearance_dictionary(normal):
        return list(normal)

    return []


def is_state_name(state: object) -> bool:
    """
    Checks whether an appearance state, as stored, names a state.

    It is a name, or a string that spells one, such as `(/b)`, which is read
    as that name. An array element that is an indirect reference, a number,
    or a string that doesn't spell a name, such as `(Yes)`, isn't one.

    Args:
        state (object): A key or element of a normal appearance (`/N`).

    Returns:
        bool: True when it names a state.
    """
    return isinstance(state, str) and state.startswith("/")


def _get_on_states(annot: DictionaryObject) -> List[NameObject]:
    """
    Gets the appearance states that check a checkbox or select a radio button.

    They are the widget's states, as `_get_states` gives them, other than
    `/Off`, that `is_state_name` accepts.

    Args:
        annot (DictionaryObject): The checkbox or radio button annotation.

    Returns:
        List[NameObject]: The states, in the order they are stored.
    """
    return [
        NameObject(each)
        for each in _get_states(annot)
        if is_state_name(each) and each != Off
    ]


def get_on_state(annot: DictionaryObject) -> Optional[NameObject]:
    """
    Gets the appearance state that checks a checkbox or selects a radio button.

    It is the first of the states that `_get_on_states` gives.

    Args:
        annot (DictionaryObject): The checkbox or radio button annotation.

    Returns:
        Optional[NameObject]: The state, or None when the widget has none.
    """
    states = _get_on_states(annot)
    return states[0] if states else None


def update_checkbox_value(annot: DictionaryObject, check: bool = False) -> None:
    """
    Updates the value of a checkbox annotation, setting it to checked or unchecked.

    This function modifies the appearance state (AS) and value (V) of the checkbox
    annotation to reflect the desired state. For a checked value, it selects the
    on state that `get_on_state` gives. For an unchecked value, it selects
    `/Off`, even when the checkbox has no `/Off` state, so viewers draw no
    appearance for it. A checkbox without an on state loses its appearance
    (AP), so PDF viewers draw it from its value. It is checked with the
    first name other than `/Off` among its own value and the value of the
    field it belongs to, as `get_widget_field` describes, or else `/Yes`.
    The field gets the same value, since viewers and other libraries read
    it there. If its widgets have different on states, each keeps its own
    state and the field gets the last filled widget's state.

    Args:
        annot (DictionaryObject): The checkbox annotation dictionary.
        check (bool): True to check the checkbox, False to uncheck it. Defaults to False.
    """
    field = get_widget_field(annot)
    state = get_on_state(annot)
    if state is None:
        if AP in annot:
            del annot[AP]
        state = next(
            (
                value
                for value in (get_entry(annot, V), get_entry(field, V))
                if isinstance(value, NameObject) and value != Off
            ),
            NameObject(Yes),
        )
    if not check:
        state = NameObject(Off)

    annot[NameObject(AS)] = state
    annot[NameObject(V)] = state
    if field is not annot:
        field[NameObject(V)] = state


def get_checkbox_value(annot: DictionaryObject) -> bool | None:
    """
    Retrieves the boolean value of a checkbox annotation.

    This function checks the value (V) of the checkbox annotation. If the value
    is not `/Off`, it means the checkbox is checked, and True is returned.
    Otherwise, if the value is `/Off` or not present, None is returned rather
    than False so unspecified fill data can be distinguished from an explicit
    unchecked value. A widget without a value of its own, such as a separate
    widget of its field, takes the value inherited from the fields above it,
    as `resolve_inherited_entry` resolves it, when that names one of the
    widget's appearance states, since other widgets of the field can have
    other on states. A null value is absent, and a `/Parent` cycle before a
    value is found reads as no value.

    Args:
        annot (DictionaryObject): The checkbox annotation dictionary.

    Returns:
        bool | None: True if the checkbox is checked, None otherwise.
    """
    value = get_entry(annot, V)
    if value is None:
        value = _get_inherited_value(annot, V)
        appearance = get_dictionary(annot, AP)
        states = get_dictionary(appearance, N) if appearance is not None else None
        if not isinstance(value, NameObject) or states is None or value not in states:
            value = None

    return True if value not in (None, Off) else None


def update_radio_value(
    annot: DictionaryObject, state: NameObject, options: Sequence[DictionaryObject]
) -> None:
    """
    Selects a radio button and clears every other widget in its group.

    The group is the options of a key, which can belong to several fields
    when they share a short name. The selected widget's field, as
    `get_widget_field` describes, is its parent, or the widget itself when it
    has a name. The selected widget's on state supplies that field's value
    (V) and the widget's appearance state (AS), even when the field doesn't
    list the widget in its `/Kids`. Each other field that an option belongs
    to gets the value /Off, so the key reads one selected option. The other
    widgets of these fields receive /Off: those in their `/Kids`, including
    those on other pages, but not a kid with a name, which is a field of its
    own, and the other options, which their `/Kids` may not list. The fields'
    Opt export mappings are preserved.

    Args:
        annot (DictionaryObject): The radio button annotation dictionary.
        state (NameObject): The widget's on state, as `get_on_state` gives it.
        options (Sequence[DictionaryObject]): The options of the widget's
            group on every page, which may belong to other fields.
    """
    field = get_widget_field(annot)
    fields = {id(field): field}
    for option in options:
        other = get_widget_field(option)
        if id(other) not in fields:
            other[NameObject(V)] = NameObject(Off)
            fields[id(other)] = other
    field[NameObject(V)] = state

    others = list(options)
    for each in fields.values():
        others.extend(
            kid
            for kid in (reference.get_object() for reference in get_array(each, Kids))
            if isinstance(kid, DictionaryObject) and not has_name(kid)
        )
    for other in others:
        if other is not annot:
            other[NameObject(AS)] = NameObject(Off)
    annot[NameObject(AS)] = state


def get_radio_value(annot: DictionaryObject) -> bool:
    """
    Retrieves the boolean value of a radio button annotation.

    This function iterates through the on states of the radio button
    annotation, as `_get_on_states` gives them, so an option reads as
    selected only when filling can select it. If the value (V) of the field it
    belongs to, as `get_widget_field` describes, matches any of these
    states, it means the radio button is selected, and True is returned.
    Otherwise, False is returned, also for a radio button without on states.
    A field without a value of its
    own takes the one inherited from the fields above it, as
    `resolve_inherited_entry` resolves it, and a `/Parent` cycle before a
    value is found reads as no value.

    Args:
        annot (DictionaryObject): The radio button annotation dictionary.

    Returns:
        bool: True if the radio button is selected, False otherwise.
    """
    value = _get_inherited_value(get_widget_field(annot), V)
    return any(value == each for each in _get_on_states(annot))


def update_dropdown_value(
    annot: DictionaryObject, widget: Dropdown, generate_appearance_streams: bool
) -> None:
    """
    Updates the value of a dropdown annotation, selecting an option from the list.

    This function sets the field's value (V) to the selected option's export
    value and its selected index (I), and removes the annotation's appearance
    (AP), as `remove_appearance` describes, or with generated appearance
    streams empties its value, as `clear_variable_text` describes. Child
    annotations write V and I to their parent field dictionary.

    Args:
        annot (DictionaryObject): The dropdown annotation dictionary.
        widget (Dropdown): The Dropdown widget object containing the selected value.
        generate_appearance_streams (bool): If True, keeps the appearance's
            border and background, which the generator then draws the
            selected option's displayed text in.
    """
    # update_widget only writes fields with a value.
    index = cast("int", widget.value)
    option = widget.options[index]
    field = get_widget_field(annot)
    field[NameObject(V)] = TextStringObject(option.export)
    field[NameObject(KEY_I)] = ArrayObject([NumberObject(index)])
    if generate_appearance_streams:
        clear_variable_text(annot)
    else:
        remove_appearance(annot)


def get_dropdown_value(annot: DictionaryObject, widget: Dropdown) -> None:
    """
    Retrieves the selected value of a dropdown annotation and updates the widget.

    This function reads the value (V) and selected indices (I) of the field the
    widget belongs to, as `get_widget_field` describes. A field without a
    value of its own takes the one inherited from the fields above it, as
    `resolve_inherited_entry` resolves it, and a `/Parent` cycle before a
    value is found reads as no value. The indices aren't inherited, so they
    are read from the field itself. V is matched against export values, then
    displayed text, and I chooses among options with the same value. A
    matching option sets the widget's value to its index, including zero for
    the first option. If no option matches, the widget's value is left
    unchanged; an initially unselected widget remains None.

    Args:
        annot (DictionaryObject): The dropdown annotation dictionary.
        widget (Dropdown): The Dropdown widget object to update with the retrieved value.
    """
    field = get_widget_field(annot)
    value = get_field_value(field)
    indices = get_entry(field, KEY_I)
    index = widget.get_selected_index(value, indices)
    if index is not None:
        widget.read_value(index)


def get_field_value(field: DictionaryObject) -> Any:
    """
    Reads the value (V) of a field, its own or inherited from the fields above it.

    A `/Parent` cycle before a value is found reads as no value, as
    `_get_inherited_value` describes.

    Args:
        field (DictionaryObject): The field, as `get_widget_field` returns it.

    Returns:
        Any: The value, or None when no field sets it.
    """
    return _get_inherited_value(field, V)


def read_dropdown(annot: DictionaryObject) -> Dropdown:
    """
    Reads the options and the selection of a dropdown annotation.

    They are read as `build_widgets` reads them, with `get_dropdown_choices`
    and `get_dropdown_value`, so `/I` chooses among options with the same
    value.

    Args:
        annot (DictionaryObject): The dropdown annotation dictionary.

    Returns:
        Dropdown: A dropdown with the annotation's choices and selected index.
    """
    dropdown = Dropdown("")
    dropdown.__dict__["choices"] = get_dropdown_choices(annot)
    get_dropdown_value(annot, dropdown)

    return dropdown


def get_selected_option(annot: DictionaryObject) -> Optional[DropdownOption]:
    """
    Gets the option that a dropdown annotation selects, as `read_dropdown` reads it.

    Args:
        annot (DictionaryObject): The dropdown annotation dictionary.

    Returns:
        Optional[DropdownOption]: The selected option, or None when no option
            matches the value.
    """
    dropdown = read_dropdown(annot)

    return None if dropdown.value is None else dropdown.options[dropdown.value]


def update_text_value(
    annot: DictionaryObject, widget: Text, generate_appearance_streams: bool
) -> None:
    """
    Updates the value of a text annotation, setting the text content.

    This function sets the value (V) of the field the widget belongs to, as
    `get_widget_field` describes, and removes the annotation's appearance
    (AP), as `remove_appearance` describes, or with generated appearance
    streams empties its value, as `clear_variable_text` describes.

    Args:
        annot (DictionaryObject): The text annotation dictionary.
        widget (Text): The Text widget object containing the text value.
        generate_appearance_streams (bool): If True, keeps the appearance's
            border and background, which the generator then draws the value
            in.
    """
    get_widget_field(annot)[NameObject(V)] = TextStringObject(widget.value)
    if generate_appearance_streams:
        clear_variable_text(annot)
    else:
        remove_appearance(annot)


def clear_variable_text(annot: DictionaryObject) -> None:
    """
    Empties the value that the appearance of a text field or dropdown draws.

    The appearance is the stream the widget shows, as `_find_shown_appearance`
    finds it. The appearance generator then draws the value again in its
    variable text section (`/Tx BMC ... EMC`), keeping the border and
    background drawn outside it. Each section is emptied in a copy of the
    stream, which goes in copies of the appearance dictionary and of the
    dictionary of states, since other widgets can share them, so the other
    states are kept. A drawing without a section gets an empty one after it
    if it draws only paths. The appearance is removed, as `remove_appearance`
    describes, when the widget shows no stream, when `empty_variable_text`
    can't empty it, such as a drawing without a section that can draw a
    value, when its stream can't be decoded, and when the field has a format
    or keystroke action, as `has_format_action` describes, since the value
    it shows isn't known. Password fields lose their appearance so the
    viewer can draw the mask.

    Args:
        annot (DictionaryObject): The widget annotation.
    """
    if get_widget_type(annot) is Text and check_field_flag(annot, PASSWORD):
        remove_appearance(annot)
        return
    states, reference = _find_shown_appearance(annot)
    normal = reference.get_object() if isinstance(reference, IndirectObject) else None
    data = None
    if isinstance(normal, StreamObject) and not has_format_action(annot):
        with suppress(DependencyError, NotImplementedError, PdfReadError, ValueError):
            data = empty_variable_text(normal.get_data())
    if data is None:
        remove_appearance(annot)
        return

    stream = StreamObject()
    for key, value in cast("StreamObject", normal).items():
        if key not in (Length, Filter, DecodeParms):
            stream[NameObject(key)] = value
    stream.set_data(data)
    added = add_object(cast("PdfWriter", cast("IndirectObject", reference).pdf), stream)
    copy = DictionaryObject(cast("DictionaryObject", get_dictionary(annot, AP)))
    if states is not None:
        states = DictionaryObject(states)
        states[NameObject(cast("NameObject", get_entry(annot, AS)))] = added
        copy[NameObject(N)] = states
    else:
        copy[NameObject(N)] = added
    annot[NameObject(AP)] = copy


def get_shown_appearance(annot: DictionaryObject) -> Optional[StreamObject]:
    """
    Gets the stream a text field or dropdown widget shows.

    The stream is found as `_find_shown_appearance` finds it.

    Args:
        annot (DictionaryObject): The widget annotation.

    Returns:
        Optional[StreamObject]: The stream, or None when the widget shows
            none.
    """
    _, reference = _find_shown_appearance(annot)
    normal = reference.get_object() if reference is not None else None
    return normal if isinstance(normal, StreamObject) else None


def _find_shown_appearance(
    annot: DictionaryObject,
) -> tuple[Optional[DictionaryObject], Optional[PdfObject]]:
    """
    Finds the entry of the stream a widget shows in its appearance (`/AP`).

    That is its normal appearance (`/N`), or, when `/N` is a dictionary of
    states, the state that its appearance state (`/AS`) names, which the
    appearance generator draws in.

    Args:
        annot (DictionaryObject): The widget annotation.

    Returns:
        tuple[Optional[DictionaryObject], Optional[PdfObject]]: The
            dictionary of states, or None when `/N` isn't one, and the
            entry, unresolved, or None when there is none.
    """
    appearance = get_dictionary(annot, AP)
    reference = dict.get(appearance, N) if appearance is not None else None
    normal = reference.get_object() if reference is not None else None
    state = get_entry(annot, AS)
    if is_appearance_dictionary(normal) and isinstance(state, NameObject):
        return normal, dict.get(normal, state)
    return None, reference


def has_format_action(annot: DictionaryObject) -> bool:
    """
    Checks whether a widget or a field above it formats its value or keystrokes.

    Such a field can show another text than its value (`/V`), as a number
    format does, so the text its appearance draws can't be checked.

    Args:
        annot (DictionaryObject): The widget annotation.

    Returns:
        bool: True if the widget or a field along its `/Parent` chain has a
            format (`/F`) or keystroke (`/K`) action in its additional
            actions (`/AA`).
    """
    node: Optional[DictionaryObject] = annot
    seen: set[int] = set()
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        actions = get_dictionary(node, AA)
        if actions is not None and (F in actions or K in actions):
            return True
        node = get_dictionary(node, Parent)
    return False


def remove_appearance(annot: DictionaryObject) -> None:
    """
    Removes the appearance (AP) of a text field or dropdown annotation.

    An appearance draws the value and style the field had when it was made,
    so it is removed when they change. PDF viewers then draw the field from
    its value (V) and default appearance (DA). `/NeedAppearances` isn't set,
    since it makes viewers draw every field again. With
    `generate_appearance_streams`, the generator draws the value in the old
    appearance, as `clear_variable_text` describes, so it is removed only
    when the widget's size changes, since the generator would keep the old
    size, or when `clear_variable_text` can't empty its value.

    Args:
        annot (DictionaryObject): The widget annotation.
    """
    if AP in annot:
        del annot[AP]


def _get_fill_state(widget: Checkbox | Text | Dropdown, value: Any) -> Any:
    """
    Gets what filling writes for a value of a checkbox, text field, or dropdown.

    This is the value, and for a dropdown selection also the option at its
    index, since filling writes that option's export value, so a dropdown
    whose selected option moved or was renamed by new choices is written
    again.

    Args:
        widget (Checkbox | Text | Dropdown): The widget.
        value (Any): The value, such as the widget's.

    Returns:
        Any: The value, or for a dropdown selection its index and option.
    """
    if isinstance(widget, Dropdown) and value is not None:
        return value, widget.options[value]

    return value


def record_pdf_value(widget: Any, value: Any = ...) -> None:
    """
    Records the value the PDF holds for a checkbox, text field, or dropdown.

    `build_widgets` records the value it reads, `PdfWrapper.fill` the value
    it writes, and `PdfWrapper` the selection a dropdown has after new
    choices, as `_pdf_value`, which `is_unchanged` compares with. Other
    widgets, including radio groups, record nothing.

    Args:
        widget (Any): The middleware widget.
        value (Any): The value the PDF holds, when it isn't the widget's.
    """
    if type(widget) in (Checkbox, Text, Dropdown):
        widget.__dict__["_pdf_value"] = _get_fill_state(
            widget, widget.value if value is ... else value
        )


def is_unchanged(widget: Any) -> bool:
    """
    Checks whether a widget still has the value the PDF holds.

    Filling doesn't write such a widget again unless its value is supplied,
    so it keeps its appearance, and other widgets its key names keep values
    that read differently, such as the widgets of a checkbox field with
    different on states.

    Args:
        widget (Any): The middleware widget.

    Returns:
        bool: True if the widget is a checkbox, not a radio group, a text
            field, or a dropdown whose value, and for a dropdown its option,
            is the one `record_pdf_value` recorded.
    """
    return "_pdf_value" in widget.__dict__ and widget.__dict__[
        "_pdf_value"
    ] == _get_fill_state(widget, widget.value)


def decode_text_stream(value: StreamObject) -> str | bytes | None:
    """
    Reads a text stream using the same encoding rules as a PDF text string.

    Args:
        value (StreamObject): The stream holding the text field's value.

    Returns:
        str | bytes | None: The decoded text, a `ByteStringObject` if pypdf
            cannot interpret the bytes as text, or None if the stream's
            filters cannot be decoded.
    """
    try:
        data = value.get_data()
    except (DependencyError, NotImplementedError, PdfReadError, ValueError):
        return None
    return create_string_object(data)


def get_text_value(annot: DictionaryObject, widget: Text) -> None:
    """
    Retrieves the text value of a text annotation and updates the widget.

    The value (V) is read from the field the widget belongs to, as
    `get_widget_field` describes. A field without a value of its own takes
    the one inherited from the fields above it, as `resolve_inherited_entry`
    resolves it. A null value is absent, and a `/Parent` cycle before a value
    is found reads as no value. A stream is decoded like a PDF text string.
    Only strings and numbers are retained. Undecodable text, streams with
    unreadable filters and unsupported value types read as no value.

    Args:
        annot (DictionaryObject): The text annotation dictionary.
        widget (Text): The Text widget object to update with the retrieved value.
    """
    value = _get_inherited_value(get_widget_field(annot), V)
    if isinstance(value, StreamObject):
        value = decode_text_stream(value)
    widget.read_value(value if isinstance(value, (str, int, float)) else None)


def get_text_field_max_length(widget: DictionaryObject) -> int | None:
    """
    Extracts the maximum length of a text field from a widget dictionary.

    The maximum length (`/MaxLen`) is resolved from the widget and the fields
    along its `/Parent` chain, so the value of the widget or a lower field
    takes precedence over the ones above it. A `/Parent` cycle before it is
    found reads as no maximum length, and so does a value that
    `parse_max_length` rejects.

    Args:
        widget (DictionaryObject): The widget dictionary to extract the max length from.

    Returns:
        int | None: The maximum length of the text field, or None
            if the max length is not specified.
    """
    return parse_max_length(_get_inherited_value(widget, MaxLen))


def get_text_field_alignment(widget: DictionaryObject) -> int | None:
    """
    Extracts the alignment (quadding) of a text field from a widget dictionary.

    The alignment (`/Q`) is resolved from the widget and the fields along its
    `/Parent` chain, so the value of the widget or a lower field takes
    precedence over the ones above it. The AcroForm's default isn't read, so
    None means that no field sets an alignment and the form's default
    applies. A `/Parent` cycle before it is found reads as no alignment, and
    so does a value that `parse_alignment` rejects.

    Args:
        widget (DictionaryObject): The widget dictionary to extract the alignment from.

    Returns:
        int | None: The alignment of the text field, or None if no field
            sets one.
    """
    return parse_alignment(_get_inherited_value(widget, Q))


def get_text_field_style(
    widget: DictionaryObject, acroform: Optional[DictionaryObject]
) -> TextStyle:
    """
    Reads the font, font size, and font color of a text field or dropdown.

    They are read from the default appearance (`/DA`) that a change to them
    edits: the widget's own, or else the one of the nearest field along its
    `/Parent` chain, or else the AcroForm's, which is the document's default,
    as `read_default_appearance` describes. A `/Parent` cycle before a `/DA`
    is found reads as no `/DA`, so a PDF with one can still be opened;
    changing the style of such a field raises instead.

    Args:
        widget (DictionaryObject): The widget dictionary.
        acroform (Optional[DictionaryObject]): The AcroForm dictionary, or
            None when the PDF has none.

    Returns:
        TextStyle: The font, font size, and font color, each None when the
            `/DA` doesn't set it.
    """
    try:
        default_appearance = resolve_inherited_entry(widget, DA, acroform).value
    except ValueError:
        default_appearance = None

    return read_default_appearance(default_appearance)


def parse_max_length(value: Any) -> int | None:
    """
    Reads a resolved `/MaxLen` as a maximum length.

    The first `/MaxLen` found decides, as viewers such as Poppler use it, so a
    malformed one isn't skipped for a valid one above it: it means that the
    field has no maximum length.

    Args:
        value (Any): The resolved `/MaxLen`, or None.

    Returns:
        int | None: The maximum length, or None unless the value is a whole
            number of at least 1.
    """
    max_length = _get_whole_number(value)
    return max_length if max_length is not None and max_length >= 1 else None


def parse_alignment(value: Any) -> int | None:
    """
    Reads a resolved `/Q` as an alignment.

    The first `/Q` found decides, as viewers such as Poppler use it, so a
    malformed one isn't skipped for a valid one above it: it means that the
    field has no alignment.

    Args:
        value (Any): The resolved `/Q`, or None.

    Returns:
        int | None: The alignment, or None unless the value is a whole number
            from 0 (left) to 2 (right).
    """
    alignment = _get_whole_number(value)
    return alignment if alignment is not None and 0 <= alignment <= 2 else None


def _get_whole_number(value: Any) -> int | None:
    """
    Converts a PDF number with a whole value, such as `2` or `2.0`, to an int.

    Args:
        value (Any): The value to convert.

    Returns:
        int | None: The number, or None for any other value, such as a name,
            a string, or a number with a fraction.
    """
    # a PDF boolean is a BooleanObject, which isn't an int
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def get_dropdown_choices(widget: DictionaryObject) -> tuple[Choice, ...]:
    """
    Extracts the choices from a dropdown widget dictionary.

    This function extracts the choices from a dropdown widget dictionary. Each
    option is returned as a string when its displayed text and export value are
    equal, or as a `(display, export)` tuple when they differ. The options
    (`/Opt`) are resolved from the widget and the fields along its `/Parent`
    chain, as `resolve_inherited_entry` resolves them, without an AcroForm
    default, so an explicitly empty option array on the widget or a lower
    field is kept even when a field above it has options. Missing or null
    options, options that aren't an array, and a `/Parent` cycle before any
    are found produce an empty tuple.

    Args:
        widget (DictionaryObject): The widget dictionary to extract the choices from.

    Returns:
        tuple[Choice, ...]: The dropdown choices, or an empty
            tuple when none exist.
    """
    choices = _get_inherited_value(widget, Opt)
    if not isinstance(choices, ArrayObject):
        return ()

    return tuple(DropdownOption.from_pdf(each).choice for each in choices)


def get_field_tooltip(widget: DictionaryObject) -> str | None:
    """
    Reads the tooltip (`/TU`) of the field a widget belongs to.

    The tooltip is the field's alternate name, which ISO 32000-1 doesn't let
    a field inherit, so it is read from the widget, as earlier versions wrote
    it there, and then from the field the widget belongs to, as
    `get_widget_field` describes, but never from a field above that. A
    missing, null, or empty tooltip is absent.

    Args:
        widget (DictionaryObject): The widget annotation dictionary.

    Returns:
        str | None: The tooltip, or None when neither sets one.
    """
    for node in (widget, get_widget_field(widget)):
        value = get_entry(node, TU)
        if value:
            return str(value)

    return None


def update_annotation_name(annot: DictionaryObject, val: str) -> None:
    """
    Updates the name of an annotation, setting the T (title) entry.

    This function modifies the T (title) entry in the annotation dictionary to
    change the field name. For child annotations that inherit their name from a
    parent field dictionary, the parent name is updated instead.

    Args:
        annot (DictionaryObject): The annotation dictionary.
        val (str): The new name for the annotation.
    """
    get_widget_field(annot)[NameObject(T)] = TextStringObject(val)


def get_field_rect(annot: DictionaryObject) -> Tuple[float, float, float, float]:
    """
    Retrieves the normalized rectangular bounding box of a field annotation.

    The PDF 'Rect' entry contains [llx, lly, urx, ury] (lower-left x, y, upper-right x, y).
    This function converts it to a normalized tuple of (x, y, width, height) in float format.

    Args:
        annot (DictionaryObject): The annotation dictionary containing the 'Rect' key.

    Returns:
        tuple: A tuple (x, y, width, height) representing the field's bounding box.

    Raises:
        UnsupportedFeatureValueError: If /Rect lacks four numeric coordinates.
    """
    rect = get_array(annot, Rect)
    if len(rect) < 4:
        msg = "Cannot read the field rectangle: /Rect must be an array of at least four numbers."
        raise UnsupportedFeatureValueError(msg)

    def coordinate(index: int) -> int | float:
        value = rect[index].get_object()
        if not isinstance(value, (int, float)):
            msg = f"Cannot read the field rectangle: /Rect[{index}] is not a number."
            raise UnsupportedFeatureValueError(msg)
        return value

    x, y = coordinate(0), coordinate(1)
    right, top = coordinate(2), coordinate(3)
    return float(x), float(y), float(abs(right - x)), float(abs(top - y))


def get_field_hidden(annot: DictionaryObject) -> bool:
    """
    Checks if a field annotation is hidden.

    This function inspects the 'F' (flags) entry of the annotation
    dictionary to determine if the Hidden flag is set.

    Args:
        annot (DictionaryObject): The annotation dictionary.

    Returns:
        bool: True if the field is hidden, False otherwise.
    """
    flags = cast("NumberObject", annot[NameObject(F)]) if F in annot else 0
    return bool(int(flags) & HIDDEN)


class InheritedEntry(NamedTuple):
    """
    An inheritable field entry resolved for a widget.

    Attributes:
        value (Any): The resolved value, or None when nothing sets the entry.
        target (DictionaryObject): Where a changed value for the widget is
            written: the widget when the value is its own, and otherwise the
            field the widget belongs to, as `get_widget_field` describes, so
            that the fields above it, which other fields can share, and the
            AcroForm default are never changed.
        source (DictionaryObject | None): The dictionary supplying the value,
            or None if the entry was absent throughout.
    """

    value: Any
    target: DictionaryObject
    source: DictionaryObject | None


def resolve_inherited_entry(
    widget: DictionaryObject, key: str, acroform: Optional[DictionaryObject]
) -> InheritedEntry:
    """
    Resolves an inheritable field entry, such as `/DA`, for a widget.

    The entry is looked up on the widget, then on each field along its
    `/Parent` chain, then in the AcroForm, whose entry is the document's
    default. A value of its own on the widget or a lower field takes
    precedence over the ones above it. A null entry is treated as absent, as
    ISO 32000-1 specifies, so the lookup continues past it. A `/Parent`
    already reached is a cycle, and raises. Otherwise, the chain ends before
    the `/Parent` of a dictionary with a name when that parent is a widget
    annotation: it can't be a field above it, but is a field of its own,
    such as a checkbox whose widget is merged with it, so the two don't share
    entries. A widget without a name still belongs to its parent, as
    `get_widget_field` describes. Not every entry is inherited, or has an
    AcroForm default, so callers choose the entries they resolve.

    Args:
        widget (DictionaryObject): The widget annotation.
        key (str): The entry to resolve, such as `/DA`.
        acroform (Optional[DictionaryObject]): The AcroForm dictionary, or
            None for an entry without a document default.

    Returns:
        InheritedEntry: The resolved value and where to write a changed value.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before the entry is
            found.
    """
    own_field = get_widget_field(widget)
    seen = {id(widget)}
    node = widget
    while True:
        value = get_entry(node, key)
        if value is not None:
            return InheritedEntry(value, widget if node is widget else own_field, node)

        parent = get_dictionary(node, Parent)
        if parent is None:
            break
        if id(parent) in seen:
            msg = f"Cannot resolve {key}: the /Parent chain of the field has a cycle."
            raise UnsupportedFeatureValueError(msg)
        if has_name(node) and get_entry(parent, Subtype) == Widget:
            break
        seen.add(id(parent))
        node = parent

    value = get_entry(acroform, key) if acroform is not None else None
    return InheritedEntry(value, own_field, acroform if value is not None else None)


def check_field_flag(widget: DictionaryObject, flag: int) -> bool:
    """
    Checks whether a field flag, such as `READ_ONLY`, is set for a widget.

    The field flags (`/Ff`) are resolved from the widget and the fields along
    its `/Parent` chain, so the flags of the widget or a lower field take
    precedence over the ones above it. The AcroForm has no default for them.
    A cycle in the chain before any flags are found reads as no flags, so a
    PDF with one can still be opened; changing a flag of such a field raises
    instead. Missing or null flags read as no flags; flags that aren't a
    number raise, as `parse_field_flags` describes.

    Args:
        widget (DictionaryObject): The widget annotation.
        flag (int): The bit flag to check.

    Returns:
        bool: True if the flag is set.

    Raises:
        ValueError: If the resolved flags aren't a number.
    """
    return bool(parse_field_flags(_get_inherited_value(widget, Ff)) & flag)


def parse_field_flags(value: Any) -> int:
    """
    Converts resolved field flags (`/Ff`) to an integer.

    Flags that aren't a number aren't read as no flags, since the field's
    actual flags are unknown, so opening the PDF or changing a flag raises
    instead, wherever along the `/Parent` chain they are found.

    Args:
        value (Any): The resolved flags, or None when nothing sets them.

    Returns:
        int: The flags, 0 when nothing sets them.

    Raises:
        ValueError: If the flags aren't a number.
    """
    if value is None:
        return 0
    # a PDF boolean is a BooleanObject, which isn't an int
    if isinstance(value, (int, float)):
        return int(value)

    # malformed PDF data, raised like the other errors of field entries
    msg = f"Cannot read the field flags: /Ff {value!r} is not a number."
    raise UnsupportedFeatureValueError(msg)


def is_pushbutton(widget: DictionaryObject) -> bool:
    """
    Checks whether the field of a widget annotation is a pushbutton.

    The flag is read from the field the widget belongs to, as
    `get_widget_field` describes, and the fields above it, as the radio flag
    is, so every widget of a field has the same type. When that field is an
    empty parent, which has no flags, it is read from the widget instead.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        bool: True if the field sets the Pushbutton flag.
    """
    # an empty parent is falsy, so the widget's own flags are read
    return check_field_flag(get_widget_field(widget) or widget, PUSHBUTTON)


def get_widget_type(widget: DictionaryObject) -> type | None:
    """
    Gets the middleware type of a widget annotation from its fixed entries.

    Image fields, which are pushbuttons, are found by their action first.
    Other widgets get the middleware type of their field type (`/FT`), which
    is resolved from the widget and the fields along its `/Parent` chain, so
    the type of the widget or a lower field takes precedence over the ones
    above it. The AcroForm has no default for it, and a `/Parent` cycle before
    it is found reads as no type, as a missing or null one does. Buttons are
    told apart by `_get_button_type`, which doesn't read their appearance
    state (`/AS`), since filling changes it: a checked checkbox whose on state
    isn't `/Yes` is still a checkbox, and a field keeps its type as it is
    filled, rebuilt, or copied.

    Args:
        widget (DictionaryObject): The widget annotation dictionary.

    Returns:
        type | None: The middleware type, such as `Checkbox`, or None if the
            annotation is not a supported widget.
    """
    if get_entry(widget, Subtype) != Widget:
        return None
    if find_pattern_match(IMAGE_PATTERN, widget):
        return Image

    field_type = _get_inherited_value(widget, FT)
    if field_type == Btn:
        return _get_button_type(widget)
    for value, _type in FIELD_TYPES:
        if field_type == value:
            return _type

    return None


def _get_button_type(widget: DictionaryObject) -> type | None:
    """
    Gets the middleware type of a widget whose field type is `/Btn`.

    A button without an appearance state (`/AS`), or whose field sets the
    Pushbutton flag, has no value, so it is neither a checkbox nor a radio
    button. The state itself isn't read, since filling changes it, so a field
    keeps its type as it is filled, rebuilt, or copied.

    A widget with a name, or without a parent field, is a field of its own,
    as `get_widget_field` describes. It is a radio button with one option
    when its flags, resolved along its `/Parent` chain, set the radio flag,
    and a checkbox otherwise, even when its parent is a button field.

    A widget without a name is an option of its parent field. It is a radio
    button when it repeats the field type, as ReportLab writes options, and
    the field is a button field, or when the field sets the radio flag. That
    flag is resolved from the field and the fields above it, not the option's
    own flags, so every option of a group has one type. Otherwise, since not
    every PDF sets the radio flag, it is a checkbox when the field's default
    value (`/DV`), resolved from the field and the fields above it, is `/Yes`
    or `/Off`, and a radio button when it isn't.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        type | None: `Checkbox`, `Radio`, or None when the widget is neither.
    """
    if AS not in widget or is_pushbutton(widget):
        return None

    field = get_dictionary(widget, Parent)
    if field is None or has_name(widget):
        return Radio if check_field_flag(widget, RADIO) else Checkbox

    if get_entry(widget, FT) == Btn:
        # reportlab creation pattern
        return Radio if _get_inherited_value(field, FT) == Btn else Checkbox
    if check_field_flag(field, RADIO):
        return Radio
    # a radio group's /DV can be /Yes or /Off too, so the radio flag comes first
    return Checkbox if _get_inherited_value(field, DV) in (Yes, Off) else Radio


def _get_inherited_value(widget: DictionaryObject, key: str) -> Any:
    """
    Reads an inheritable entry of a widget without an AcroForm default.

    A `/Parent` cycle reached before the entry is found reads as no entry, so
    a PDF with one can still be opened; changing such an entry raises instead.

    Args:
        widget (DictionaryObject): The widget annotation.
        key (str): The entry to read, such as `/Ff`.

    Returns:
        Any: The resolved value, or None when nothing sets the entry.
    """
    try:
        return resolve_inherited_entry(widget, key, None).value
    except ValueError:
        return None
