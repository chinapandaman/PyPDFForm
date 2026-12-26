"""
Share widget annotations and parent fields stored inline, as earlier versions of
PyPDFForm could save them, with their copies in the field tree, so that a page
and the field tree refer to one object.
"""

from typing import cast

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, IndirectObject, NameObject

from ...backends.pypdf.adapter import (
    add_object,
    edit_pdf,
    get_array,
    get_dictionary,
    write_pdf,
)
from ...core.pdf_names import Annots, P, Parent
from ..versions import get_version, set_version
from .copy_finder import CopyFinder
from .copy_index import merge_inline
from .graph import is_widget_annotation


def share_inline_fields(pdf: bytes, reader: PdfReader) -> bytes:
    """
    Shares inline widget annotations and parent fields with the field tree.

    Widget annotations and fields should be indirect objects, so that a page
    and the field tree share one object. PDFs saved by earlier versions of
    PyPDFForm can list a widget inline in a page's `/Annots`, or a field inline
    in its child's `/Parent`, with a separate copy in the field tree. Such PDFs
    are rewritten with `share_inline_objects`, keeping their header version.
    Other PDFs are returned unchanged.

    Args:
        pdf (bytes): The PDF stream to read.
        reader (PdfReader): The PDF, as pypdf reads it.

    Returns:
        bytes: The PDF stream whose page widgets and their parents are indirect
            objects shared with the field tree.
    """
    if not _has_inline_fields(reader):
        return pdf

    writer = edit_pdf(pdf)
    share_inline_objects(writer)
    result = write_pdf(writer)

    return set_version(result, get_version(result), get_version(pdf))


def _has_inline_fields(reader: PdfReader) -> bool:
    """
    Checks whether a page lists an inline widget or one with an inline parent.

    Args:
        reader (PdfReader): The PDF reader.

    Returns:
        bool: True if a widget annotation in a page's `/Annots`, or a field on
            its `/Parent` chain, is stored inline.
    """
    for page in reader.pages:
        for annot in get_array(page, Annots):
            widget = annot.get_object()
            if is_widget_annotation(widget) and (
                not isinstance(annot, IndirectObject) or _has_inline_parent(widget)
            ):
                return True

    return False


def _has_inline_parent(obj: DictionaryObject) -> bool:
    """
    Checks whether a field on the `/Parent` chain of an object is stored inline.

    Args:
        obj (DictionaryObject): A widget annotation or field.

    Returns:
        bool: True if a `/Parent` along the chain is not an indirect reference.
    """
    seen = set()
    while get_dictionary(obj, Parent) is not None and id(obj) not in seen:
        seen.add(id(obj))
        if not isinstance(obj.raw_get(Parent), IndirectObject):
            return True
        obj = cast("DictionaryObject", get_dictionary(obj, Parent))

    return False


def share_inline_objects(writer: PdfWriter) -> None:
    """
    Makes inline page widgets and their inline parents shared indirect objects.

    Each widget stored inline in a page's `/Annots` is replaced with a
    reference. Its copy in the field tree is reused when the widget's parent
    `/Kids`, or the AcroForm `/Fields` array for a widget without a parent,
    has an indirect entry that is on no page and has the widget's `/T` and
    `/Rect`. An entry whose `/P` is the page listing the widget is preferred,
    even when the widget's own `/P` names another page; an entry without `/P`
    is considered only when none has such a `/P`, and a reused entry keeps its
    `/P` when the widget's `/P` is not that page. Each field stored inline in
    the `/Parent` of a page widget or of such a field is replaced the same way,
    reusing an entry of its own container that has its `/T` and lists the
    child in `/Kids`.
    A reused entry is updated with `merge_inline`, so references to it, such
    as `/CO` entries or actions, now refer to the object on the page. An
    entry is reused only when it is the one exact copy among the matching
    entries, or the only matching entry. Otherwise the inline object becomes
    a new indirect object, added to its container.

    Copies are looked up in an index of each container, as `CopyFinder`
    describes, so the time grows with the size of the field tree rather than
    with the number of entries times the number of inline objects. Only a
    malformed field tree, such as one with many entries of the same name,
    can still make the lookups read many values. The lookups count each
    entry, array element, and dictionary value they read or compare, and a
    key or string once more for every 64 characters. Once they have counted
    more than 100,000 values, plus 64 for each inline object handled and for
    each entry of each container searched so far, each remaining inline
    object becomes a new indirect object, as when its match is not unique.

    Args:
        writer (PdfWriter): The PDF writer to update in place.
    """
    finder = CopyFinder(writer)

    for page in writer.pages:
        annots = get_array(page, Annots)
        for index, annot in enumerate(annots):
            widget = annot.get_object()
            if not is_widget_annotation(widget):
                continue
            if not isinstance(annot, IndirectObject):
                annot = _share_inline_widget(
                    writer,
                    widget,
                    cast("IndirectObject", page.indirect_reference),
                    finder,
                )
                finder.replace(annots, index, annot)
            _share_inline_parents(writer, annot, finder)


def _share_inline_widget(
    writer: PdfWriter,
    widget: DictionaryObject,
    page: IndirectObject,
    finder: "CopyFinder",
) -> IndirectObject:
    """
    Returns the reference that replaces an inline page widget.

    Args:
        writer (PdfWriter): The PDF writer that owns the page and field tree.
        widget (DictionaryObject): The inline widget annotation.
        page (IndirectObject): The page whose `/Annots` lists the widget.
        finder (CopyFinder): Finds the widget's copy, and records that the
            returned reference is used for a page widget.

    Returns:
        IndirectObject: The reused copy, or a new indirect object.
    """
    container, copy = finder.find_widget_copy(widget, page)
    reference = copy if copy is not None else add_object(writer, widget)
    finder.claim(reference)
    if copy is None:
        finder.append(container, reference)
    else:
        merge_inline(
            cast("DictionaryObject", copy.get_object()),
            widget,
            () if widget.get(P) == page else (P,),
        )

    return reference


def _share_inline_parents(
    writer: PdfWriter, child: IndirectObject, finder: "CopyFinder"
) -> None:
    """
    Replaces inline fields along the `/Parent` chain of an indirect object.

    Args:
        writer (PdfWriter): The PDF writer that owns the field tree.
        child (IndirectObject): A page widget, referenced indirectly.
        finder (CopyFinder): Finds the copies of the inline fields.
    """
    obj = cast("DictionaryObject", child.get_object())
    seen = set()
    while (parent := get_dictionary(obj, Parent)) is not None and id(obj) not in seen:
        seen.add(id(obj))
        reference = obj.raw_get(Parent)
        if not isinstance(reference, IndirectObject):
            reference = _share_inline_parent(writer, parent, child, finder)
            obj[NameObject(Parent)] = reference
            finder.changed(obj, child)
        child = reference
        obj = cast("DictionaryObject", reference.get_object())


def _share_inline_parent(
    writer: PdfWriter,
    parent: DictionaryObject,
    child: IndirectObject,
    finder: "CopyFinder",
) -> IndirectObject:
    """
    Returns the reference that replaces an inline parent field.

    Args:
        writer (PdfWriter): The PDF writer that owns the field tree.
        parent (DictionaryObject): The inline parent field.
        child (IndirectObject): The child whose `/Parent` it is.
        finder (CopyFinder): Finds the parent's copy.

    Returns:
        IndirectObject: The reused copy, or a new indirect object.
    """
    container, copy = finder.find_parent_copy(parent, child)
    if copy is None:
        reference = add_object(writer, parent)
        finder.append(container, reference)
        return reference

    finder.merge(copy, parent)
    return copy
