"""
Module representing a dropdown widget.

This module defines the Dropdown class, which is a subclass of the
Widget class. It represents a dropdown form field in a PDF document.
It also defines DropdownOption, the single representation used to convert
dropdown options between public choices and PDF option arrays.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from pypdf.generic import ArrayObject, TextStringObject

from ...core.errors import InvalidInputValueError, field_label
from ...core.rules.properties import nullable
from ...core.rules.sequences import FONT_RULES, Choice, Choices
from ...core.rules.values import Selection
from .base import PreparedValue, PropertyUpdate, Widget

if TYPE_CHECKING:
    from collections.abc import Sequence


class AddedOption(NamedTuple):
    """
    What a string value that added an option to a dropdown changed.

    An added option is appended, so the selection the PDF holds doesn't move.

    Attributes:
        position (int): The position of the choices change it queued among
            the widget's queued hooks.
        choices (tuple[Choice, ...] | None): The choices before it.
    """

    position: int
    choices: tuple[Choice, ...] | None


@dataclass(frozen=True)
class DropdownOption:
    """
    Represents one dropdown option with its displayed text and export value.

    Public choices use a string when both values are equal, or a
    `(display, export)` sequence when they differ. PDF option arrays store the
    same pair in the opposite order, `[export, display]`, and a field's `/V`
    holds the export value of the selected option.

    Attributes:
        display (str): The text shown for the option.
        export (str): The value stored in the PDF when the option is selected.
    """

    display: str
    export: str

    @classmethod
    def from_choice(cls, choice: Choice) -> DropdownOption:
        """
        Creates an option from a public choice.

        Args:
            choice (Choice): A string used as both the displayed
                text and export value, or a `(display, export)` sequence.

        Returns:
            DropdownOption: The option described by the choice.
        """
        if isinstance(choice, str):
            return cls(choice, choice)
        display, export = choice
        return cls(display, export)

    @classmethod
    def from_pdf(cls, entry: Any) -> DropdownOption:
        """
        Creates an option from an entry of a PDF `/Opt` array.

        Args:
            entry (Any): A text string used as both values, or an
                `[export, display]` array.

        Returns:
            DropdownOption: The option described by the entry.
        """
        entry = entry.get_object()
        if isinstance(entry, str):
            return cls(str(entry), str(entry))
        return cls(str(entry[1]), str(entry[0]))

    @property
    def choice(self) -> Choice:
        """
        Returns the option in the public choices format.

        Returns:
            Choice: The displayed text when it equals the export
                value, otherwise a `(display, export)` tuple.
        """
        if self.display == self.export:
            return self.display
        return self.display, self.export

    def to_pdf(self) -> ArrayObject:
        """
        Returns the option as an entry of a PDF `/Opt` array.

        Returns:
            ArrayObject: The `[export, display]` array for the option.
        """
        return ArrayObject(
            [TextStringObject(self.export), TextStringObject(self.display)]
        )


class Dropdown(Widget[int]):
    """
    Represents a dropdown widget in a PDF form.

    Inherits from the Widget class and provides specific functionality
    for handling dropdown form fields. The stored value is an option index; string
    assignments select the option whose displayed text or export value matches,
    or are appended as a new choice when none does. Strings matching options that
    differ are rejected. Integer indices must identify an existing option.
    Replacing the choices keeps the selected option, found by its export value,
    and clears the selection when no new option has it.

    Assigning None puts back the selection the PDF holds, `held_value`, and
    cancels the options that string values added since the choices were last
    assigned or written, which are recorded as `AddedOption`s. If writing new
    choices fails, the selection from before them is restored, or the
    selection the PDF holds when None was the last value assigned since.

    Key attributes:
        font (str): The font of the dropdown field, as the font resource name
            its default appearance uses, such as `/Helv`.
        choices (tuple[str | tuple[str, str], ...]): The available options,
            stored as a tuple whatever sequence other than a string is
            assigned. Each is a string when its displayed text and export
            value are equal, or a `(display, export)` tuple when they differ.
        value (int | None): The index of the selected choice in the choices.

    Methods:
        schema_definition: Returns a schema definition for the dropdown's value.
        sample_value: Returns a sample value for the dropdown.
    """

    TYPE_SPECIFIC_PROPERTIES = frozenset({"font", "font_size", "font_color", "choices"})
    READ_PROPERTIES = Widget.READ_PROPERTIES | {
        "font",
        "font_size",
        "font_color",
        "choices",
    }
    PROPERTY_RULES = {
        **Widget.PROPERTY_RULES,
        **FONT_RULES,
        "choices": Choices(),
    }

    def __init__(
        self,
        name: str | None,
        value: int | None = None,
    ) -> None:
        """
        Initializes a dropdown widget.

        Besides common widget state, dropdowns register hooks for font updates
        and choice replacement.

        Args:
            name (str | None): The name of the dropdown.
            value (int | None): The initial value of the dropdown. Defaults to None.

        Attributes:
            font (str): The font resource name of the dropdown field, such as
                `/Helv`. Defaults to None.
            font_size (float): The font size of the dropdown field, where 0
                sizes the text to fit. Defaults to None.
            font_color (tuple): The RGB font color of the dropdown field.
                Defaults to None.
            choices (tuple[str | tuple[str, str], ...]): The choices for the
                dropdown, as strings or `(display, export)` tuples.
        """
        super().__init__(name, value)
        self.SET_ATTR_TRIGGER_HOOK_MAP.update(
            {
                "font": "update_text_field_font",
                "choices": "update_dropdown_choices",
                "font_size": "update_text_field_font_size",
                "font_color": "update_text_field_font_color",
            }
        )

        self.font: str | None = None
        self.font_size: float | None = None
        self.font_color: tuple | None = None
        self.choices: Sequence[Choice] | None = None

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Sets an attribute, keeping the selected option when choices are replaced.

        Replacing the choices moves the selection to the option that
        `follow_selection` finds, or clears it, as `move_dropdown_selection`
        does in the PDF, and so does the selection the PDF holds. Both
        selections from before the first new choices are kept as committed
        values, which a failed read restores, as `revert_property_updates`
        describes. Choices assigned explicitly end the options that assigning
        None cancels, as `assign_value` describes.

        Args:
            name (str): The name of the attribute.
            value (Any): The value of the attribute.
        """
        # the choices are first assigned during construction
        options = self.options if name == "choices" and name in self.__dict__ else None
        super().__setattr__(name, value)
        if options is not None:
            self._committed_values.setdefault("_value", self.value)
            self.__dict__["_value"] = self.follow_selection(
                self.value, options, self.options
            )
            # apply_value keeps the options values added before it adds one
            self.__dict__["_added_options"] = ()
            # the PDF's selection moves the same way when the choices are written
            held = self.held_value
            moved = self.follow_selection(held, options, self.options)
            if moved != held:
                self._committed_values.setdefault("_pdf_held", held)
                self.held_value = moved

    def prepare_property(self, name: str, value: Any) -> tuple[object, PropertyUpdate]:
        """
        Validates a hooked property value before the widget changes.

        New choices are stored, and passed to their hook, as a tuple of
        strings and `(display, export)` tuples, as reading the PDF gives them,
        so changing the assigned list or its pairs afterwards changes neither
        the widget nor the PDF. The choices must be a sequence other than a
        string, such as a list, and each choice a string or a
        `(display, export)` pair of strings, which becomes a string when both
        are equal.

        Args:
            name (str): The name of the property.
            value (Any): The proposed value of the property.

        Returns:
            tuple[object, PropertyUpdate]: The value to store on the widget and
                the hook and argument to queue.

        Raises:
            InvalidInputError: Raised when a property that can't be cleared
                is set to None, or a value is of the wrong type, such as
                choices given as a string, which is also a `TypeError`, or
                when a value is out of range, not finite, or of the wrong
                length, such as a choice with three items, which is also a
                `ValueError`.
        """
        stored, update = super().prepare_property(name, value)
        if update[0] == "update_dropdown_choices":
            choices = tuple(
                DropdownOption.from_choice(each).choice for each in update[1]
            )
            return choices, (update[0], choices)

        return stored, update

    @staticmethod
    def follow_selection(
        index: int | None,
        options: Sequence[DropdownOption],
        new_options: Sequence[DropdownOption],
    ) -> int | None:
        """
        Finds the selected option among replacement options by its export value.

        A field's `/V` holds the export value of the selected option, so the
        selection follows it to its index in the new options. When several new
        options have it, the selection keeps its index if that option is one
        of them, as `get_selected_index` uses `/I`, and otherwise takes the
        first.

        Args:
            index (int | None): The selected index in `options`, or None.
            options (Sequence[DropdownOption]): The options being replaced.
            new_options (Sequence[DropdownOption]): The replacement options.

        Returns:
            int | None: The index of the selected option in `new_options`, or
                None when nothing is selected or no new option has its export
                value.
        """
        if index is None:
            return None

        export = options[index].export
        matches = [i for i, each in enumerate(new_options) if each.export == export]
        if index in matches:
            return index

        return matches[0] if matches else None

    @property
    def value(self) -> int | None:
        """
        Gets the current value of the dropdown.

        Returns:
            int | None: The selected index, or None when nothing is selected.
        """
        return super().value

    @value.setter
    def value(self, value: str | int | None) -> None:
        """
        Sets the value of the dropdown.

        If the value is a string, it selects the option whose displayed text
        or export value matches it. If none matches, the string value is
        added to the choices, and its new index is used. Integer values are checked
        against the current choices before being stored.

        Args:
            value (str | int | None): The value to set. Can be a string
                (displayed text or export value) or an integer (index).

        Raises:
            InvalidInputError: If the value is neither an integer nor a
                string, which is also a `TypeError`, or an integer index is
                outside the current choices, or a string matches options that
                differ, which is also a `ValueError`. None puts back the
                selection the PDF holds, as `assign_value` describes.
            InvalidOperationError: If the PDF is signed and the value isn't
                None, as `Widget.assign_value` describes.
        """
        self.assign_value(value)

    @property
    def options(self) -> tuple[DropdownOption, ...]:
        """
        Returns the current choices as options with explicit export values.

        Returns:
            tuple[DropdownOption, ...]: The options, in choice order.
        """
        return tuple(DropdownOption.from_choice(each) for each in self.choices or ())

    def prepare_value(self, value: str | int | None) -> PreparedValue[int]:
        """
        Prepares a dropdown selection without changing its value or choices.

        Integer indices are checked against the current choices. Strings are
        normalized to the index of the option whose displayed text or export
        value matches, or staged as a new last option, keeping the existing
        choices and their export values. New choices do not trigger hooks until
        the prepared selection is applied.

        Args:
            value (str | int | None): The displayed text, export value, index, or None.

        Returns:
            PreparedValue: The selected index and any replacement choices.

        Raises:
            InvalidInputError: If an integer index is outside the current
                choices, or a string matches options that differ. It is also a
                `ValueError`.
        """
        self.validate_choice_index(value)
        if isinstance(value, str):
            index = self._get_option_index(value)
            if index is None:
                choices = (*(self.choices or ()), value)
                return PreparedValue(len(choices) - 1, choices)
            value = index

        return super().prepare_value(value)

    def apply_value(self, update: PreparedValue[int]) -> None:
        """
        Applies a previously prepared dropdown selection.

        Replacement choices are stored through the existing attribute setter
        so their PDF update hook is queued before the selected index is stored.
        Validation and option lookup are not repeated during application.
        Choices that a string value adds are recorded as an `AddedOption`, so
        assigning None can cancel them, as `assign_value` describes.

        Args:
            update (PreparedValue): The prepared selection and optional choices.
        """
        if update.choices is not None:
            records = self.__dict__.get("_added_options", ())
            record = AddedOption(len(self.hooks_to_trigger), self.__dict__["choices"])
            self.choices = update.choices
            self.__dict__["_added_options"] = (*records, record)
        super().apply_value(update)

    def assign_value(self, value: Any) -> None:
        """
        Assigns a value from the caller.

        None first cancels the options that string values added, as
        `_cancel_added_options` describes, and then puts back the selection
        the PDF holds, as `Widget.assign_value` describes. While new choices
        are queued, whether the value is None is recorded, which decides what
        a failed read restores, as `revert_property_updates` describes.

        Args:
            value (Any): The value from the caller.
        """
        if value is None:
            self._cancel_added_options()
        super().assign_value(value)
        if "choices" in self._committed_values:
            self.__dict__["_selects_pdf"] = value is None

    def _cancel_added_options(self) -> None:
        """
        Cancels the options that string values added since the choices were
        last assigned or written.

        Each queued choices change is removed, newest first, rather than a
        change back being queued, so the PDF's options are left as they are.
        When no other new choices remain queued, what those changes kept for
        a failed read is dropped too, so a value assigned later is kept.
        """
        records = self.__dict__.get("_added_options", ())
        for record in reversed(records):
            del self.hooks_to_trigger[record.position]
            self.__dict__["choices"] = record.choices
        self.__dict__["_added_options"] = ()

        choices_hook = self.SET_ATTR_TRIGGER_HOOK_MAP["choices"]
        if records and all(hook != choices_hook for hook, _ in self.hooks_to_trigger):
            for name in ("choices", "_value", "_pdf_held"):
                self._committed_values.pop(name, None)

    def clear_property_updates(self) -> None:
        """
        Clears queued hooks and committed values, and the options values added.

        Once the hooks are applied, the PDF holds the added options, and once
        they are reverted, the options are gone, so neither can be cancelled.
        """
        super().clear_property_updates()
        self.__dict__["_added_options"] = ()
        self.__dict__["_selects_pdf"] = False

    def revert_property_updates(self) -> None:
        """
        Discards queued hooks and restores their properties' committed values.

        When new choices are discarded, the selection is the one from before
        them, as `__setattr__` kept it, even when options share an export
        value or the new choices cleared it, so a selection assigned since,
        which referred to the discarded choices, is dropped. If the last value
        assigned since was None, it is the selection the PDF holds instead,
        since None means that selection.
        """
        selects_pdf = self.__dict__.get("_selects_pdf", False)
        super().revert_property_updates()
        if selects_pdf:
            self.__dict__["_value"] = self.held_value

    @property
    def value_rule(self) -> Selection:
        """
        Returns the rule for the dropdown's values: the index of an option,
        or a string.

        Its schema leaves out the strings that match options that differ,
        which selecting rejects.

        Returns:
            Selection: The rule, which also gives the dropdown's schema.
        """
        return Selection(
            len(self.choices or []), strings=True, ambiguous=self.ambiguous_values()
        )

    def validate_choice_index(self, value: object) -> None:
        """
        Validates an integer selection against the current dropdown choices.

        Other values, including strings normalized during preparation and
        None for an unset selection, are checked by `value_rule` when they
        come from the caller.

        Args:
            value (object): The proposed value of the dropdown.

        Raises:
            InvalidInputError: If an integer index is outside the current
                choices. It is also a `ValueError`.
        """
        if isinstance(value, int) and not isinstance(value, bool):
            self.value_rule.check_index(value, field_label(self.name, self))

    def _get_option_index(self, value: str) -> int | None:
        """
        Gets the index of the option whose displayed text or export value matches.

        Identical options, with the same displayed text and export value, are
        interchangeable, so the first is used.

        Args:
            value (str): The displayed text or export value to search for.

        Returns:
            int | None: The index of the option if found, otherwise None.

        Raises:
            InvalidInputError: If the value matches options that differ. It is
                also a `ValueError`.
        """
        options = self.options
        matches = [
            i for i, each in enumerate(options) if value in (each.display, each.export)
        ]
        if len({options[i] for i in matches}) > 1:
            msg = (
                f"{field_label(self.name, self)}: Value {value!r} matches the "
                f"options at indices {matches}; use an option index instead."
            )
            raise InvalidInputValueError(msg)

        return matches[0] if matches else None

    def get_selected_index(self, value: Any, indices: Any) -> int | None:
        """
        Gets the index of the option selected by a PDF field value.

        Export values are matched first, because a field's `/V` holds the export
        value. Displayed text is matched only when no export value matches, so
        fields filled with displayed text are still read. Among matching options,
        the first index in `/I`, which can be an indirect object, is used when it
        is one of them; otherwise the first match is used.

        Args:
            value (Any): The field's `/V` entry.
            indices (Any): The field's `/I` entry.

        Returns:
            int | None: The index of the selected option, or None when no option
                matches.
        """
        options = self.options
        # array elements are not resolved by subscripting
        hint = (
            indices[0].get_object() if isinstance(indices, list) and indices else None
        )
        for matches in (
            [i for i, each in enumerate(options) if each.export == value],
            [i for i, each in enumerate(options) if each.display == value],
        ):
            if matches:
                return hint if hint in matches else matches[0]

        return None

    def ambiguous_values(self) -> list[str]:
        """
        Returns the strings that match options that differ.

        Returns:
            list[str]: The sorted displayed texts and export values that a string
                selection rejects.
        """
        matches = defaultdict(set)
        for each in self.options:
            matches[each.display].add(each)
            matches[each.export].add(each)

        return sorted(value for value, options in matches.items() if len(options) > 1)

    @property
    def schema_definition(self) -> dict:
        """
        Returns the schema definition for the dropdown.

        It is the schema of `value_rule`: an integer option index bounded by
        the current choices, which has the tooltip as its description, a
        string other than those matching options that differ, or null, which
        leaves the value as it is.

        Returns:
            dict: A dictionary representing the schema definition.
        """
        result = nullable(self.value_rule.json_schema())
        result["anyOf"][0].update(self.schema_description)
        return result

    @property
    def sample_value(self) -> int | None:
        """
        Returns a sample value for the dropdown.

        The sample value is used to generate example data for the
        dropdown field. It selects the last available option, or returns None
        when no choices are available so sample data can omit the field.

        Returns:
            int | None: The last option index, or None when there are no choices.
        """
        return len(self.choices) - 1 if self.choices else None
