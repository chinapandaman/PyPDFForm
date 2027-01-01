"""
Find what PDF viewers would draw themselves in a form, rather than show.

A digital signature covers the bytes of a PDF, including the appearance
streams of its fields. A viewer draws a field itself when the form asks it
to (`/NeedAppearances` true), or when the field has a value but no normal
appearance stream, and the signature doesn't cover what it draws, so
`sign_field` signs only a PDF without either.
"""

from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    ByteStringObject,
    DictionaryObject,
    StreamObject,
    TextStringObject,
)

from ...backends.pypdf.adapter import get_dictionary, get_entry
from ...core.errors import AppearancesNeededError, quote_key
from ...core.pdf_names import AcroForm, NeedAppearances, V
from ...model.widgets.dropdown import Dropdown
from ...model.widgets.text import Text
from .graph import FieldGraph, WidgetOccurrence
from .inheritance import get_inherited_value
from .types import get_widget_type
from .values import get_shown_appearance


def check_shown_by_viewers(
    root: DictionaryObject, graph: FieldGraph, use_full_widget_name: bool, subject: str
) -> None:
    """
    Checks that PDF viewers would show the form as its PDF has it, drawing nothing.

    The form must not ask them to draw its fields (`/NeedAppearances` true),
    and no widget may need them to, as `find_drawn_by_viewers` finds them.

    Args:
        root (DictionaryObject): The catalog of the PDF.
        graph (FieldGraph): The graph of the PDF.
        use_full_widget_name (bool): Whether to name the fields by their fully
            qualified names.
        subject (str): What fails, for errors, such as
            `Cannot sign signature field 'signature'`.

    Raises:
        InvalidOperationError: If viewers would draw a field. It is an
            `AppearancesNeededError`, which names the fields and their pages,
            and also a `ValueError`.
    """
    if asks_viewers_to_draw(root):
        msg = (
            f"{subject}: the form asks PDF viewers to draw its fields "
            "(/NeedAppearances), and the signature wouldn't cover what they draw."
        )
        raise AppearancesNeededError(msg)
    drawn = {
        (
            each.widget.full_key if use_full_widget_name else each.widget.short_key,
            each.page,
        ): None
        for each in find_drawn_by_viewers(graph)
    }
    if drawn:
        fields = ", ".join(f"{quote_key(name)} on page {page}" for name, page in drawn)
        what, verb, them = (
            ("field", "has", "it") if len(drawn) == 1 else ("fields", "have", "them")
        )
        msg = (
            f"{subject}: {what} {fields} {verb} a value but no appearance "
            f"stream, so PDF viewers would draw {them}, and the signature "
            "wouldn't cover what they draw."
        )
        raise AppearancesNeededError(msg)


def asks_viewers_to_draw(root: DictionaryObject) -> bool:
    """
    Checks whether a form asks PDF viewers to draw its fields.

    Args:
        root (DictionaryObject): The catalog of the PDF.

    Returns:
        bool: True if the form's `/NeedAppearances` is true.
    """
    form = get_dictionary(root, AcroForm)
    value = get_entry(form, NeedAppearances) if form is not None else None
    return isinstance(value, BooleanObject) and value.value


def find_drawn_by_viewers(graph: FieldGraph) -> list[WidgetOccurrence]:
    """
    Finds the widgets on pages that PDF viewers would draw themselves.

    These are the widgets of text fields and dropdowns, as `get_widget_type`
    gives their types, whose value isn't empty, as `is_empty_value`
    describes, and that show no stream, as `get_shown_appearance` finds it:
    `/AP/N`, or the state of `/N` that `/AS` selects. The value is read from
    the widget, so it is the widget's own `/V` or the one it inherits from
    its fields, as a viewer reads it, even for a widget without a name whose
    field has no value. A field without a value may lack a stream, since a
    viewer shows it empty either way.

    Args:
        graph (FieldGraph): The graph of the PDF.

    Returns:
        list[WidgetOccurrence]: The widgets, in page order.
    """
    return [
        occurrence
        for occurrence in graph.widgets
        if get_widget_type(occurrence.widget.obj) in (Text, Dropdown)
        and not is_empty_value(get_inherited_value(occurrence.widget.obj, V))
        and get_shown_appearance(occurrence.widget.obj) is None
    ]


def is_empty_value(value: object) -> bool:
    """
    Checks whether a field's value shows nothing.

    Args:
        value (object): The value (`/V`), resolved, or None when no field
            sets it.

    Returns:
        bool: True for no value, an empty string, which a UTF-16 string with
            only its byte order mark decodes to, an empty stream, or an array
            of such values, such as no selected options.
    """
    if value is None or isinstance(value, (TextStringObject, ByteStringObject)):
        return not value
    if isinstance(value, ArrayObject):
        return all(is_empty_value(each.get_object()) for each in value)
    if isinstance(value, StreamObject):
        return not value.get_data()
    return False
