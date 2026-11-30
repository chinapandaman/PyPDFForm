# -*- coding: utf-8 -*-
"""
JSON schemas for the PyPDFForm update CLI commands.

The schemas are made from the rules that the library checks property values
and renames with, so the CLI accepts the same values as the library.
"""

from ... import PdfWrapper, Widgets
from ...lib.middleware.rules import nullable
from ...lib.template import count_widget_occurrences
from ...lib.wrapper import RENAME_ARGUMENT_RULES
from ..common import without_unnamed

WIDGET_TYPES = (
    Widgets.Text,
    Widgets.Checkbox,
    Widgets.Radio,
    Widgets.Dropdown,
    Widgets.Image,
    Widgets.Signature,
)
"""The widget classes whose properties `update field` changes."""

BOUNDS = frozenset({"x", "y", "width", "height"})
"""The properties that `update bounds` changes rather than `update field`."""


def property_schemas() -> dict:
    """
    Makes the schema of each property that `update field` changes.

    Each is the schema of the property's rule, which also accepts null when
    a widget type can clear the property, such as `tooltip`. A property that
    several widget types have, such as `font_size`, has one rule. Whether a
    field's type has a property is checked by the library.

    Returns:
        dict: The schemas, by property name.
    """
    result = {}
    for cls in WIDGET_TYPES:
        for name, rule in cls.PROPERTY_RULES.items():
            if name in BOUNDS:
                continue
            schema = rule.json_schema()
            result[name] = (
                nullable(schema) if name in cls.CLEARABLE_PROPERTIES else schema
            )
    return result


def field_schema() -> dict:
    """
    Makes the schema of the data file of `update field`.

    Returns:
        dict: An object of each field's property changes, by field name.
    """
    return {
        "type": "object",
        "patternProperties": {".+": field_options_schema()},
        "additionalProperties": False,
    }


def field_options_schema() -> dict:
    """
    Makes the schema of one field's property changes.

    Returns:
        dict: The schema.
    """
    return {
        "type": "object",
        "properties": property_schemas(),
        "additionalProperties": False,
    }


def rename_options_schema(index_count: int | None = None) -> dict:
    """
    Makes the schema of one rename: the new key, and the index of the widget.

    Args:
        index_count (int | None): How many widgets have the field's key, the
            indices the rename can name, or None for any index, such as for a
            radio group, which renames all its options.

    Returns:
        dict: The schema.
    """
    index = RENAME_ARGUMENT_RULES["index"].json_schema()
    if index_count is not None:
        index["maximum"] = index_count - 1
    return {
        "type": "object",
        "properties": {
            "new_key": RENAME_ARGUMENT_RULES["new_key"].json_schema(),
            "index": index,
        },
        "required": ["new_key"],
        "additionalProperties": False,
    }


def rename_schema(wrapper: PdfWrapper | None = None) -> dict:
    """
    Makes the schema of the data file of `update rename`.

    Each item renames one field. With a wrapper, a field's index is one of
    its widgets, as `commit_widget_key_updates` checks; a key that isn't the
    key of a field is left to the command, which reports it.

    Args:
        wrapper (PdfWrapper | None): The PDF whose fields are renamed, or None
            for any field. Defaults to None.

    Returns:
        dict: The schema.
    """
    properties = {}
    if wrapper is not None:
        occurrences = count_widget_occurrences(wrapper.read())
        properties = {
            key: rename_options_schema(
                None if isinstance(widget, Widgets.Radio) else occurrences.get(key, 0)
            )
            for key, widget in without_unnamed(wrapper.widgets).items()
        }
    return {
        "type": "array",
        "items": {
            "type": "object",
            "minProperties": 1,
            "maxProperties": 1,
            "properties": properties,
            "additionalProperties": rename_options_schema(),
        },
    }


RENAME_SCHEMA = rename_schema()
"""The schema of the data file of `update rename`, for any PDF."""
