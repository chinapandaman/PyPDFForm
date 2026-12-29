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
from .inheritance import InheritedValues


def find_signed_fields(graph: FieldGraph) -> list[FieldNode]:
    """
    Finds the fields and widgets that hold a signature, in the order found.

    Each field and widget that the graph found from the catalog and the
    pages is looked at, including those without middleware and fields
    above others, which their fields inherit the value of. One holds a
    signature when its type, its own or inherited, is `/Sig` and its value,
    its own or inherited, isn't null, whatever the value is, or when its
    own value is a signature dictionary of any field: one with `/Type /Sig`
    or `/DocTimeStamp`, a `/ByteRange` or a `/Contents`. A field above
    holding a signature dictionary is found, and so are the signature
    fields that inherit it. Inherited entries are read with
    `InheritedValues`, so each field above others is read once.

    Args:
        graph (FieldGraph): The graph of the PDF.

    Returns:
        list[FieldNode]: The fields and widgets whose value is a signature.
    """
    types, values = InheritedValues(FT), InheritedValues(V)
    return [
        node
        for node in graph.nodes.values()
        if _is_signature(get_entry(node.obj, V))
        or (types.get(node.obj) == Sig and values.get(node.obj) is not None)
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
