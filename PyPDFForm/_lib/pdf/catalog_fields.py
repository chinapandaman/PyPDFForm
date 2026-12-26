"""
List the top-level fields of page widgets in the AcroForm `/Fields` array,
followed by the entries that the array already had, each field once.
"""

from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

from ..backends.pypdf.adapter import get_array, get_dictionary
from ..core.pdf_names import AcroForm, Fields

FieldKey = tuple[int, int] | tuple[int]


def list_catalog_fields(
    root: DictionaryObject, fields: ArrayObject, seen_fields: set[FieldKey]
) -> None:
    """
    Lists the other entries of the AcroForm `/Fields` array after the page fields.

    Args:
        root (DictionaryObject): The catalog, which gets an AcroForm dictionary
            when it has none.
        fields (ArrayObject): The fields of the page widgets, which become the
            new `/Fields` array.
        seen_fields (set[FieldKey]): The keys of the listed fields.
    """
    acroform = get_dictionary(root, AcroForm)
    if acroform is None:
        acroform = DictionaryObject({})
        root[NameObject(AcroForm)] = acroform
    for field_ref in get_array(acroform, Fields):
        list_field(field_ref, fields, seen_fields)
    acroform[NameObject(Fields)] = fields


def list_field(
    field_ref: IndirectObject | DictionaryObject,
    fields: ArrayObject,
    seen_fields: set[FieldKey],
) -> None:
    """
    Lists a field unless it is already listed.

    Args:
        field_ref (IndirectObject | DictionaryObject): A root reference or
            inline field.
        fields (ArrayObject): The fields listed so far, extended in place.
        seen_fields (set[FieldKey]): The keys of the listed fields, extended
            in place.
    """
    field_key = _field_reference_key(field_ref)
    if field_key not in seen_fields:
        fields.append(field_ref)
        seen_fields.add(field_key)


def _field_reference_key(field_ref: IndirectObject | DictionaryObject) -> FieldKey:
    """
    Returns a stable key for deduplicating root fields in one writer.

    Args:
        field_ref (IndirectObject | DictionaryObject): A root reference or inline field.

    Returns:
        FieldKey: Object number and generation, or the inline object's identity.
    """
    field_object = field_ref.get_object()
    indirect_reference = getattr(field_object, "indirect_reference", field_ref)
    if isinstance(indirect_reference, IndirectObject):
        return indirect_reference.idnum, indirect_reference.generation
    return (id(field_object),)
