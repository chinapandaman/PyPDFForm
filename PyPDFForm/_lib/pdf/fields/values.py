"""
Read and write the values of widgets: the states of checkboxes and radio
buttons, the selection of dropdowns and the text of text fields, with the
appearances a new value replaces, and whether a widget still has the value
the PDF holds.
"""

from collections.abc import Sequence
from contextlib import suppress
from typing import TYPE_CHECKING, Any, cast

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

from ...backends.pypdf.adapter import add_object, get_array, get_dictionary, get_entry
from ...core.constants import PASSWORD
from ...core.pdf_names import (
    AA,
    AP,
    AS,
    KEY_I,
    DecodeParms,
    F,
    Filter,
    K,
    Kids,
    Length,
    N,
    Off,
    Parent,
    V,
    Yes,
)
from ...model.widgets.checkbox import Checkbox
from ...model.widgets.dropdown import Dropdown, DropdownOption
from ...model.widgets.text import Text
from ..content_section import empty_variable_text
from ..objects import has_name, is_appearance_dictionary
from .inheritance import get_inherited_value
from .keys import get_widget_field
from .properties import get_dropdown_choices
from .types import check_field_flag, get_widget_type

if TYPE_CHECKING:
    from pypdf import PdfWriter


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


def _get_on_states(annot: DictionaryObject) -> list[NameObject]:
    """
    Gets the appearance states that check a checkbox or select a radio button.

    They are the widget's states, as `_get_states` gives them, other than
    `/Off`, that `is_state_name` accepts.

    Args:
        annot (DictionaryObject): The checkbox or radio button annotation.

    Returns:
        list[NameObject]: The states, in the order they are stored.
    """
    return [
        NameObject(each)
        for each in _get_states(annot)
        if is_state_name(each) and each != Off
    ]


def get_on_state(annot: DictionaryObject) -> NameObject | None:
    """
    Gets the appearance state that checks a checkbox or selects a radio button.

    It is the first of the states that `_get_on_states` gives.

    Args:
        annot (DictionaryObject): The checkbox or radio button annotation.

    Returns:
        NameObject | None: The state, or None when the widget has none.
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
        value = get_inherited_value(annot, V)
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
    value = get_inherited_value(get_widget_field(annot), V)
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
    `get_inherited_value` describes.

    Args:
        field (DictionaryObject): The field, as `get_widget_field` returns it.

    Returns:
        Any: The value, or None when no field sets it.
    """
    return get_inherited_value(field, V)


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


def get_selected_option(annot: DictionaryObject) -> DropdownOption | None:
    """
    Gets the option that a dropdown annotation selects, as `read_dropdown` reads it.

    Args:
        annot (DictionaryObject): The dropdown annotation dictionary.

    Returns:
        DropdownOption | None: The selected option, or None when no option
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


def get_shown_appearance(annot: DictionaryObject) -> StreamObject | None:
    """
    Gets the stream a text field or dropdown widget shows.

    The stream is found as `_find_shown_appearance` finds it.

    Args:
        annot (DictionaryObject): The widget annotation.

    Returns:
        StreamObject | None: The stream, or None when the widget shows
            none.
    """
    _, reference = _find_shown_appearance(annot)
    normal = reference.get_object() if reference is not None else None
    return normal if isinstance(normal, StreamObject) else None


def _find_shown_appearance(
    annot: DictionaryObject,
) -> tuple[DictionaryObject | None, PdfObject | None]:
    """
    Finds the entry of the stream a widget shows in its appearance (`/AP`).

    That is its normal appearance (`/N`), or, when `/N` is a dictionary of
    states, the state that its appearance state (`/AS`) names, which the
    appearance generator draws in.

    Args:
        annot (DictionaryObject): The widget annotation.

    Returns:
        tuple[DictionaryObject | None, PdfObject | None]: The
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
    node: DictionaryObject | None = annot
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
    value = get_inherited_value(get_widget_field(annot), V)
    if isinstance(value, StreamObject):
        value = decode_text_stream(value)
    widget.read_value(value if isinstance(value, (str, int, float)) else None)
