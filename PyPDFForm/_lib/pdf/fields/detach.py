"""
Detach fields and widgets from the AcroForm field tree, and check whether an
object or one of its ancestors was detached.
"""

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject

from ...backends.pypdf.adapter import get_array, get_dictionary
from ...core.pdf_names import AcroForm, Fields, Kids, Parent


def _has_ancestor_in(
    obj: DictionaryObject, objects: dict[int, DictionaryObject]
) -> bool:
    """
    Checks whether any object along the `/Parent` chain of an object is listed.

    Args:
        obj (DictionaryObject): A field or widget annotation.
        objects (dict[int, DictionaryObject]): Objects keyed by their `id`.

    Returns:
        bool: True if an ancestor of `obj` is in `objects`.
    """
    seen = {id(obj)}
    node = get_dictionary(obj, Parent)
    while node is not None and id(node) not in seen:
        if id(node) in objects:
            return True
        seen.add(id(node))
        node = get_dictionary(node, Parent)

    return False


def is_detached(obj: object, detached: dict[int, DictionaryObject]) -> bool:
    """
    Checks whether an object or one of its ancestors was detached.

    Args:
        obj (object): A resolved object, such as a `/CO` entry.
        detached (dict[int, DictionaryObject]): Detached objects keyed by `id`.

    Returns:
        bool: True if `obj` is a detached field or widget, or a descendant of one.
    """
    return id(obj) in detached or (
        isinstance(obj, DictionaryObject) and _has_ancestor_in(obj, detached)
    )


def detach_field(writer: PdfWriter, field: DictionaryObject) -> list[DictionaryObject]:
    """
    Detaches a field or widget and its emptied ancestors from the AcroForm tree.

    The object is removed from its parent's `/Kids`. A parent left without
    kids is detached the same way, stopping at the first parent with remaining
    kids, at the top of the tree, or at a `/Parent` cycle. Every detached
    object is then removed from the AcroForm's root `/Fields` array, so a
    field listed there although it has a parent, or whose ancestors form a
    cycle, doesn't stay in the form. Resolved objects are compared by
    identity so unrelated fields with the same name keep their references.
    Page annotations are not changed.

    Args:
        writer (PdfWriter): The PDF writer that owns the field tree.
        field (DictionaryObject): The field or widget annotation to detach.

    Returns:
        list[DictionaryObject]: The detached objects: `field` followed by each
            emptied ancestor.
    """
    result = [field]
    parent = get_dictionary(field, Parent)
    while parent is not None:
        kids = get_array(parent, Kids)
        kids[:] = [kid for kid in kids if kid.get_object() is not field]
        if kids or any(parent is each for each in result):
            break
        field = parent
        result.append(field)
        parent = get_dictionary(field, Parent)

    acroform = get_dictionary(writer.root_object, AcroForm) or DictionaryObject()
    fields = get_array(acroform, Fields)
    fields[:] = [
        reference
        for reference in fields
        if not any(reference.get_object() is each for each in result)
    ]

    return result
