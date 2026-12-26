"""
The widget property hook that changes the choices of a dropdown, and the move
of its selection once every hook has run.
"""

from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from ...backends.pypdf.adapter import get_entry
from ...core.pdf_names import KEY_I, Opt, V
from ...core.rules.sequences import Choice
from ...model.widgets.dropdown import Dropdown, DropdownOption
from ...pdf.fields.inheritance import resolve_inherited_entry
from ...pdf.fields.keys import get_widget_field
from ...pdf.fields.values import get_field_value, read_dropdown
from .fields import remove_field_entry


def update_dropdown_choices(annot: DictionaryObject, val: tuple[Choice, ...]) -> None:
    """
    Updates the choices in a dropdown field annotation.

    This function modifies the Opt entry of the field to change the available
    choices in the dropdown field. The options are resolved from the widget and
    the fields along its `/Parent` chain, as `get_dropdown_choices` reads them,
    and the new options replace the widget's own, and are otherwise written to
    the field the widget belongs to, as `resolve_inherited_entry` describes,
    so every widget of the field gets them and fields above it, which other
    fields can share, are not changed. String choices
    use the same export and display value. Two-item sequences are written as
    `[export, display]` PDF option arrays from the user-facing
    `(display, export)` order. `trigger_widget_hooks` calls it only for
    dropdown annotations, so a text field with the same short name keeps its
    entries. The selection moves once all options are written, as
    `move_dropdown_selection` describes.

    Args:
        annot (DictionaryObject): The annotation dictionary for the dropdown field.
        val (tuple[Choice, ...]): The new choices, as strings or `(display, export)` pairs.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before any options are
            found.
    """
    resolve_inherited_entry(annot, Opt, None).target[NameObject(Opt)] = ArrayObject(
        [DropdownOption.from_choice(each).to_pdf() for each in val]
    )


def move_dropdown_selection(
    annot: DictionaryObject, before: Dropdown, choices: list[tuple[Choice, ...]]
) -> None:
    """
    Moves the selection of a dropdown field to follow its new choices.

    The selection is read before any options are written, through the last
    widget of the field, as `build_widgets` reads it, and follows each new
    list of choices in turn by its export value, as `Dropdown.follow_selection`
    finds it, as the wrapper's widget does, and it is cleared when a list
    doesn't have it. A value that selected no option selects the new option
    it names, if any, as reopening reads it, and one that names no option
    before or after, such as text typed into an editable dropdown, is kept.
    The value (V) and selected index (I) of the field are written as filling
    writes them unless they already name the selected option by its export
    value, which also replaces a displayed text that earlier versions
    filled. A cleared selection removes them from the field, as
    `remove_field_entry` removes entries, so it raises when a field above
    still supplies a value, after removing them.

    Args:
        annot (DictionaryObject): The last widget of the field.
        before (Dropdown): The options and selection the widget had, as
            `read_dropdown` reads them.
        choices (list[tuple[Choice, ...]]): Each replacement the field got, in order.

    Raises:
        ValueError: If a field above the field, which other fields can share,
            still supplies a value after the selection is cleared, or the
            `/Parent` chain has a cycle before one is found.
    """
    index, options = before.value, before.options
    for each in choices:
        new = tuple(DropdownOption.from_choice(choice) for choice in each)
        index = Dropdown.follow_selection(index, options, new)
        options = new

    field = get_widget_field(annot)
    if before.value is not None and index is None:
        # a new list doesn't have the selected option
        field.pop(NameObject(KEY_I), None)
        remove_field_entry(
            annot, V, lambda widget: resolve_inherited_entry(widget, V, None).value
        )
        return

    after = read_dropdown(annot)
    if before.value is None:
        # a value that selected no option selects the new one it names, if any
        index = after.value
    if index is None:
        return

    export = after.options[index].export
    indices = get_entry(field, KEY_I)
    if (
        after.value != index
        or get_field_value(field) != export
        or (
            isinstance(indices, list)
            and [each.get_object() for each in indices] != [index]
        )
    ):
        field[NameObject(V)] = TextStringObject(export)
        field[NameObject(KEY_I)] = ArrayObject([NumberObject(index)])
