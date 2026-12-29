"""
Find the signatures that a PDF's fields hold.

A field holds a signature when its value (`/V`) is one, whatever middleware
PyPDFForm has for it. The form's signature flags (`/SigFlags`) and a
signature field without a value don't make a PDF signed, and finding a
signature doesn't check that it is valid.
"""

from pypdf.generic import DictionaryObject

from ...backends.pypdf.adapter import get_entry, get_name
from ...core.pdf_names import FT, ByteRange, Contents, DocTimeStamp, Sig, V
from ...core.pdf_names import Type as PdfType
from .graph import FieldGraph, FieldNode
from .inheritance import get_inherited_value


def find_signed_fields(graph: FieldGraph) -> list[FieldNode]:
    """
    Finds the fields and widgets that hold a signature, in the order found.

    Each field and widget that the graph found from the catalog and the
    pages is looked at, including those without middleware and fields
    above others, which their fields inherit the value of. One holds a
    signature when its own value isn't null and its type, its own or
    inherited, is `/Sig`, or when the value is a signature dictionary of
    any field: one with `/Type /Sig` or `/DocTimeStamp`, a `/ByteRange` or
    a `/Contents`.

    Args:
        graph (FieldGraph): The graph of the PDF.

    Returns:
        list[FieldNode]: The fields and widgets whose value is a signature.
    """
    return [
        node
        for node in graph.nodes.values()
        if (value := get_entry(node.obj, V)) is not None
        and (get_inherited_value(node.obj, FT) == Sig or _is_signature(value))
    ]


def _is_signature(value: object) -> bool:
    """
    Checks whether a field's value is a signature dictionary.

    Args:
        value (object): The resolved value.

    Returns:
        bool: True if it is a dictionary of type `/Sig` or `/DocTimeStamp`,
            or with a `/ByteRange` or `/Contents`.
    """
    if not isinstance(value, DictionaryObject):
        return False
    return get_name(value, PdfType) in (Sig, DocTimeStamp) or any(
        get_entry(value, key) is not None for key in (ByteRange, Contents)
    )
