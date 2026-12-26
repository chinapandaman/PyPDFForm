"""
Read the fully qualified names of fields, which form actions use to name them.
"""

from pypdf.generic import DictionaryObject

from ...backends.pypdf.adapter import get_dictionary, get_entry
from ...core.pdf_names import Parent, T
from .graph import FieldGraph


def get_field_names(graph: FieldGraph) -> set:
    """
    Gets the fully qualified names of the fields in a PDF.

    These are the names of the fields in the AcroForm field tree, walked from
    the `/Fields` array through `/Kids`, and of the widget annotations on
    pages, including widgets whose field is missing from the tree. A name
    joins the partial names (`/T`) of a field and its ancestors with dots,
    which is how form actions name fields. A `/T` that is not a text string,
    such as a null, is treated as absent. Each object is visited once.

    Args:
        graph (FieldGraph): The fields before or after removal.

    Returns:
        set: The fully qualified names of the fields.
    """
    result = set()
    stack = [(node, "") for node in graph.roots]
    seen = set()
    while stack:
        node, prefix = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        name = get_entry(node.obj, T)
        if isinstance(name, str):
            prefix = f"{prefix}.{name}" if prefix else str(name)
            result.add(prefix)
        stack.extend((graph.nodes[key], prefix) for key in node.children)

    for occurrence in graph.widgets:
        if name := get_full_name(occurrence.widget.obj):
            result.add(name)

    return result


def get_full_name(obj: DictionaryObject) -> str:
    """
    Gets the fully qualified name of a field or widget from its ancestors.

    Args:
        obj (DictionaryObject): A field or widget annotation.

    Returns:
        str: The partial names (`/T`) along its `/Parent` chain, outermost
            first, joined with dots. The chain ends at a cycle.
    """
    parts = []
    seen = set()
    node: DictionaryObject | None = obj
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        name = get_entry(node, T)
        if isinstance(name, str):
            parts.append(str(name))
        node = get_dictionary(node, Parent)

    return ".".join(reversed(parts))
