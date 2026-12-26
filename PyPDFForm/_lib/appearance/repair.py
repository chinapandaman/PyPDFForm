"""
Make the appearances (`/AP`) of page widgets valid for output.

`repair_appearance` removes an appearance that isn't an appearance dictionary,
such as the value string that earlier versions of PyPDFForm wrote, and keeps
the states of checkboxes and radio buttons, with an appearance state (`/AS`)
that names one of them. `repair_checkbox_state` repairs the state of a
checkbox left without an appearance.
"""

from typing import cast

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    StreamObject,
)

from ..backends.pypdf.adapter import add_object, get_entry
from ..core.pdf_names import AP, AS, BBox, D, Form, N, Off, R, Subtype, Type, V, XObject
from ..model.widgets.checkbox import Checkbox
from ..model.widgets.radio import Radio
from ..pdf.fields.keys import get_widget_field
from ..pdf.fields.properties import get_field_rect
from ..pdf.fields.types import get_widget_type
from ..pdf.fields.values import is_state_name
from ..pdf.objects import is_appearance_dictionary
from .streams import resolve_entry


def repair_appearance(writer: PdfWriter, widget: DictionaryObject) -> None:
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


def repair_checkbox_state(widget: DictionaryObject) -> None:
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
    inherited = resolve_entry(widget, V, None)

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
        value = resolve_entry(get_widget_field(widget), V, None)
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
