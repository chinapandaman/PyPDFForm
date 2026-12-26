# pyright: reportArgumentType=error, reportAttributeAccessIssue=error, reportIndexIssue=error
# pyright: reportUnnecessaryTypeIgnoreComment=error
"""Static examples checked by pyright . Each ignore must match an actual diagnostic."""

from typing import assert_type

from pypdf.generic import DictionaryObject, IndirectObject

from PyPDFForm import PdfWrapper
from PyPDFForm._lib.model.widgets.base import (
    PreparedValue,
    PropertyUpdate,
    Widget,
    property_update,
)
from PyPDFForm._lib.model.widgets.dropdown import Dropdown, DropdownOption
from PyPDFForm._lib.model.widgets.radio import Radio
from PyPDFForm._lib.model.widgets.text import Text
from PyPDFForm._lib.operations.style.choices import update_dropdown_choices
from PyPDFForm._lib.operations.style.fields import update_field_tooltip
from PyPDFForm._lib.operations.style.hooks import trigger_widget_hooks
from PyPDFForm._lib.pdf.fields.keys import get_widget_field, get_widget_key


def check_choices(dropdown: Dropdown, text: Text, radio: Radio) -> None:
    assert_type(dropdown.font, str | None)
    assert_type(text.font, str | None)
    _ = radio.font  # pyright: ignore[reportAttributeAccessIssue]
    _ = text.choices  # pyright: ignore[reportAttributeAccessIssue]
    dropdown.choices = ["One", ("Two", "2")]
    dropdown.value = None
    assert_type(dropdown.value, int | None)
    assert_type(text.value, str | None)
    assert_type(radio.value, int | None)
    update = dropdown.prepare_value("2")
    assert_type(update, PreparedValue[int])
    dropdown.apply_value(update)
    DropdownOption.from_choice(("Two", "2", "extra"))  # pyright: ignore[reportArgumentType]
    dropdown.apply_value(PreparedValue("2"))  # pyright: ignore[reportArgumentType]
    radio.prepare_value("2")  # pyright: ignore[reportArgumentType]


def check_properties(widget: Widget, dropdown: Dropdown, radio: Radio) -> None:
    assert_type(widget.prepare_property("x", 12.5)[1], PropertyUpdate)
    assert_type(dropdown.prepare_property("choices", ["One"])[1], PropertyUpdate)
    _, update = radio.prepare_property("x", 12.5)
    assert_type(update, PropertyUpdate)
    if update[0] == "update_field_x":
        assert_type(update[1], float)
    property_update("update_field_x", 12.5)
    property_update("update_field_x", [12.5])  # pyright: ignore[reportCallIssue, reportArgumentType]
    dropdown.hooks_to_trigger.append(("update_field_x", 12.5))
    dropdown.hooks_to_trigger.append(("update_dropdown_choices", (("Two", "2"),)))
    dropdown.hooks_to_trigger.append(("update_field_x", [12.5]))  # pyright: ignore[reportArgumentType]
    dropdown.hooks_to_trigger.append(("update_field_readonly", "yes"))  # pyright: ignore[reportArgumentType]
    dropdown.hooks_to_trigger.append(("update_dropdown_choices", ("One", 2)))  # pyright: ignore[reportArgumentType]


def check_fields(annot: DictionaryObject, reference: IndirectObject) -> None:
    assert_type(get_widget_key(annot, True), str)
    assert_type(get_widget_key(annot, False), str | None)
    assert_type(get_widget_field(annot), DictionaryObject)
    update_field_tooltip(annot, None)
    update_dropdown_choices(annot, ("One", ("Two", "2")))
    trigger_widget_hooks(b"", {"choice": Dropdown("choice")}, False)
    trigger_widget_hooks(b"", {"choice": annot}, False)  # pyright: ignore[reportArgumentType]
    get_widget_field(reference)  # pyright: ignore[reportArgumentType]
    update_dropdown_choices("field", ("One",))  # pyright: ignore[reportArgumentType]


def check_arguments(data: dict[str, str]) -> None:
    form = PdfWrapper(need_appearances=True)
    form.fill(data, readonly=True)
    form.fill({"total": 1.5, "choice": None})
    form.fill({}, readonly="yes")  # pyright: ignore[reportArgumentType]
    form.fill({}, unknown=True)  # pyright: ignore[reportCallIssue]
