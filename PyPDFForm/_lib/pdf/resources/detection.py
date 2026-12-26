"""
Check with pypdf whether a resource that content streams can use has a name
that isn't ASCII, check whether a name that pikepdf reads isn't UTF-8, and
choose new names.

pypdf reads a name that isn't UTF-8 in another encoding, such as GBK, so such a
name isn't ASCII when pypdf reads it. Without one, no resource needs a new
name, as `content_names` describes.
"""

from collections.abc import Iterable
from re import escape, fullmatch

from pypdf import PdfReader
from pypdf.generic import DictionaryObject, StreamObject

from ...backends.pypdf.adapter import get_array, get_dictionary, get_entry
from ...core.constants import RESOURCE_NAME_PREFIXES
from ...core.pdf_names import (
    AP,
    DR,
    IX,
    KEY_I,
    MK,
    RI,
    Annots,
    D,
    ExtGState,
    Font,
    G,
    N,
    Pattern,
    R,
    Resources,
    SMask,
    Subtype,
    Widget,
    XObject,
)


def has_non_ascii_resource_names(pdf: PdfReader) -> bool:
    """
    Checks whether a resource that content streams can use has a name that isn't ASCII.

    These are the resources of pages, including the ones they inherit, of the
    appearance streams and icons of their annotations, and of the form
    XObjects, tiling patterns, Type 3 fonts, and soft masks that those
    resources lead to, which are the ones `ContentNames` finds. The fonts
    that annotations other than widgets have of their own (`/DR`), which
    `load_form` also renames, are checked too. pypdf reads a name that isn't
    UTF-8 as text that isn't ASCII, so without one, there is none to rename.
    Each resource dictionary is read once, so a cycle ends.

    Args:
        pdf (PdfReader): The PDF.

    Returns:
        bool: True if a name isn't ASCII.
    """
    pending: list[DictionaryObject | None] = []
    for page in pdf.pages:
        # pypdf gives a page the resources it inherits
        pending.append(get_dictionary(page, Resources))
        for annot in get_array(page, Annots):
            annot = annot.get_object()
            if isinstance(annot, DictionaryObject):
                pending.extend(_get_annotation_resources(annot))

    return _has_non_ascii_names(pending)


def _get_annotation_resources(
    annot: DictionaryObject,
) -> list[DictionaryObject | None]:
    """
    Gets the resources of an annotation that `has_non_ascii_resource_names` checks.

    Args:
        annot (DictionaryObject): The annotation.

    Returns:
        list[DictionaryObject | None]: The resources of its appearance
            streams and icons, as `_get_appearance_resources` gives them,
            and its own fonts unless it is a widget.
    """
    result = _get_appearance_resources(annot)
    own = get_dictionary(annot, DR)
    if own is not None and get_entry(annot, Subtype) != Widget:
        result.append(own)
    return result


def _has_non_ascii_names(pending: list[DictionaryObject | None]) -> bool:
    """
    Checks the names in resource dictionaries, and in the ones they lead to.

    Args:
        pending (list[DictionaryObject | None]): The resource dictionaries
            to start from, with None for a stream without one. The list is
            used up.

    Returns:
        bool: True if a name isn't ASCII.
    """
    seen: set[int] = set()
    while pending:
        resources = pending.pop()
        if resources is None or id(resources) in seen:
            continue
        seen.add(id(resources))
        for kind in RESOURCE_NAME_PREFIXES:
            entries = get_dictionary(resources, kind)
            if entries is None:
                continue
            if not all(name.isascii() for name in entries):
                return True
            pending.extend(_get_inner_resources(kind, entries))

    return False


def _get_appearance_resources(
    annot: DictionaryObject,
) -> list[DictionaryObject | None]:
    """
    Gets the resources of an annotation's appearance streams and icons.

    These are its normal, rollover, and down appearances (`/AP`), each a
    stream or a dictionary of streams by appearance state, and the icons of
    a push button (`/MK`).

    Args:
        annot (DictionaryObject): The annotation, such as a widget.

    Returns:
        list[DictionaryObject | None]: The resource dictionary of each
            stream, or None for a stream without one.
    """
    streams: list[object] = []
    appearances = get_dictionary(annot, AP)
    for key in (N, R, D):
        value = get_entry(appearances, key) if appearances is not None else None
        if isinstance(value, StreamObject):
            streams.append(value)
        elif isinstance(value, DictionaryObject):
            streams.extend(each.get_object() for each in value.values())
    characteristics = get_dictionary(annot, MK)
    if characteristics is not None:
        streams.extend(get_entry(characteristics, key) for key in (KEY_I, RI, IX))

    return [
        get_dictionary(each, Resources)
        for each in streams
        if isinstance(each, StreamObject)
    ]


def _get_inner_resources(
    kind: str, entries: DictionaryObject
) -> list[DictionaryObject | None]:
    """
    Gets the resources of the content streams that resources lead to.

    These are form XObjects, tiling patterns, Type 3 fonts, whose glyphs are
    content streams, and the groups of soft masks of graphics states. Any
    such resource with resources of its own is followed, which finds more
    than the ones that are content streams, such as an image with resources.

    Args:
        kind (str): The kind of the resources, such as `/XObject`.
        entries (DictionaryObject): The resources of that kind, by name.

    Returns:
        list[DictionaryObject | None]: Their resource dictionaries, with
            None for a resource without one.
    """
    if kind not in (XObject, Pattern, Font, ExtGState):
        return []

    result = []
    for value in entries.values():
        value = value.get_object()
        if kind == ExtGState and isinstance(value, DictionaryObject):
            mask = get_dictionary(value, SMask)
            value = get_dictionary(mask, G) if mask is not None else None
        if isinstance(value, DictionaryObject):
            result.append(get_dictionary(value, Resources))

    return result


def is_undecodable(name: str) -> bool:
    """
    Checks whether a name that pikepdf reads isn't UTF-8.

    pikepdf reads each byte of a name that isn't UTF-8 as a surrogate, such as
    `\\udcba` for the byte `0xBA`.

    Args:
        name (str): The name, such as `/F1`.

    Returns:
        bool: True if it isn't UTF-8.
    """
    return any("\udc80" <= each <= "\udcff" for each in name)


def get_new_name(names: Iterable[str], prefix: str) -> str:
    """
    Gets the lowest numbered name with a prefix that isn't one of some names.

    Only names that are exactly the prefix followed by ASCII decimal digits
    take a number.

    Args:
        names (Iterable[str]): The names, such as the names of the fonts of a
            PDF.
        prefix (str): The prefix, such as `/F`.

    Returns:
        str: The name, such as `/F2`.
    """
    taken = set()
    for name in names:
        if isinstance(name, str) and fullmatch(rf"{escape(prefix)}[0-9]+", name):
            taken.add(int(name[len(prefix) :]))

    number = 1
    while number in taken:
        number += 1
    return f"{prefix}{number}"
