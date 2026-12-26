"""
Read the key that identifies a widget, with or without its parents' names, and
the field that holds a widget's own entries.
"""

from collections.abc import Mapping
from typing import Literal, overload

from pypdf.generic import DictionaryObject, NameObject, PdfObject, TextStringObject

from ...backends.pypdf.adapter import get_dictionary, get_entry
from ...core.pdf_names import Parent, T
from ..objects import has_name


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
