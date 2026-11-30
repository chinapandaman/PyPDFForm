# -*- coding: utf-8 -*-
"""
JSON schemas for the PyPDFForm create CLI commands.

The schemas are made from the rules that the library checks the fields,
raw elements, and annotations with, as `Arguments.json_schema` describes, so
the CLI accepts the same values as the library. They are made for each PDF,
since a page must be a page of the PDF.
"""

from ... import Annotations, Fields, RawElements

FIELD_TYPES = {
    "text": Fields.TextField,
    "check": Fields.CheckBoxField,
    "radio": Fields.RadioGroup,
    "dropdown": Fields.DropdownField,
    "image": Fields.ImageField,
    "signature": Fields.SignatureField,
}
"""The field classes that `create field` makes, by input group."""

RAW_TYPES = {
    "text": RawElements.RawText,
    "image": RawElements.RawImage,
    "line": RawElements.RawLine,
    "rectangle": RawElements.RawRectangle,
    "circle": RawElements.RawCircle,
    "ellipse": RawElements.RawEllipse,
}
"""The raw element classes that `create raw` draws, by input group."""

ANNOTATION_TYPES = {
    "text": Annotations.TextAnnotation,
    "link": Annotations.LinkAnnotation,
    "highlight": Annotations.HighlightAnnotation,
    "underline": Annotations.UnderlineAnnotation,
    "squiggly": Annotations.SquigglyAnnotation,
    "strikeout": Annotations.StrikeOutAnnotation,
    "stamp": Annotations.RubberStampAnnotation,
}
"""The annotation classes that `create annotation` adds, by input group."""


def group_schema(types: dict, page_count: int) -> dict:
    """
    Makes the schema of a data file that groups objects by type.

    Each group is a list of objects of its class, each described by the
    class's `json_schema`.

    Args:
        types (dict): The classes, by group name, such as `FIELD_TYPES`.
        page_count (int): The number of pages of the PDF.

    Returns:
        dict: The schema.
    """
    return {
        "type": "object",
        "properties": {
            name: {"type": "array", "items": cls.json_schema(page_count)}
            for name, cls in types.items()
        },
        "additionalProperties": False,
    }
