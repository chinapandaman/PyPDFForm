# -*- coding: utf-8 -*-
"""
Renames the fields of PDFs that are merged, so that their names don't collide.

`PdfArray.merge_forms` merges the PDFs that `rename_collisions` returns. A
name collides when an earlier PDF has an outermost field with that name, or a
field with a key that starts with it. The later PDF's field names have it
replaced by `<name>-<n>`, where `n` counts the PDFs that rename the name, so the
second is `<name>-1` and the third `<name>-2`, skipping a name that a key with
it could already be, as `_get_reserved` describes. Without renaming, each PDF
is compared with the earlier PDFs as given, to report every collision.
"""

from io import BytesIO
from typing import Dict, List, NamedTuple, Sequence, Set

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from .constants import AcroForm, Annots, Fields, Kids, Parent, Subtype, T, Widget
from .template import get_keyed_widgets, get_widget_positions
from .utils import get_array, get_dictionary, get_entry, has_name


class RenamedFields(NamedTuple):
    """
    The PDFs that `rename_collisions` returns, with what it renamed.

    Attributes:
        streams (List[bytes]): Each PDF, with its fields renamed. A PDF whose
            fields keep their names is the one given.
        names (List[dict]): For each PDF, the key of each of its fields after
            renaming, by its key before.
        collisions (List[List[str]]): For each PDF, the root names and keys
            that an earlier PDF has, as renamed when renaming, in the order
            they are found.
        unrenamable (List[List[str]]): For each PDF, the colliding names and
            keys that have no part to rename, such as `.`, which only has
            periods.
    """

    streams: List[bytes]
    names: List[dict]
    collisions: List[List[str]]
    unrenamable: List[List[str]]


class _Names:
    """
    The names that renaming gives, `<name>-<n>`, each unique.

    Attributes:
        taken (Set[str]): The names that renaming doesn't give: those of the
            PDFs, and those it gave.
        counts (Dict[str, int]): The next `n` for each name.
    """

    def __init__(self, taken: Set[str]) -> None:
        """
        Initializes the names.

        Args:
            taken (Set[str]): The names that renaming doesn't give, as
                `_get_reserved` gives them for the PDFs.
        """
        super().__init__()
        self.taken = taken
        self.counts: Dict[str, int] = {}

    def give(self, name: str) -> str:
        """
        Gives the next name for a field with a name.

        Args:
            name (str): The field's name.

        Returns:
            str: `<name>-<n>`, with the smallest `n` that is at least the
                one given last for the name plus one, and that isn't taken.
        """
        number = self.counts.get(name, 1)
        while f"{name}-{number}" in self.taken:
            number += 1
        self.counts[name] = number + 1
        result = f"{name}-{number}"
        self.taken.add(result)
        return result


def rename_collisions(
    streams: Sequence[bytes], use_full_widget_name: bool, rename: bool
) -> RenamedFields:
    """
    Renames the fields of PDFs whose names collide with an earlier PDF's.

    The PDFs are taken in order, and their keys are full names when
    `use_full_widget_name` is. A key collides when an earlier PDF has it, and
    an outermost field with a name, as `_get_tops` finds it, when an earlier
    PDF has one with its name, so every full name stays unique. The first
    part of a colliding name or key that isn't empty is replaced in the PDF's
    field names, as `_replace` describes, so the fields below a renamed field
    move with it and the fields a key reaches keep one key. A new name isn't a
    part of a name or key of the PDFs, as `_get_reserved` describes, so no
    new key is one that a PDF has. A field without a name, keyed None or
    `""`, keeps it.

    Without renaming, the PDFs and keys are unchanged, and each PDF is
    compared with the earlier PDFs as given, so a collision with a name that
    renaming would replace in an earlier PDF is reported too.

    Args:
        streams (Sequence[bytes]): The PDFs, in merge order. An empty one has no
            fields.
        use_full_widget_name (bool): Whether the keys are full names.
        rename (bool): Whether to rename the colliding fields.

    Returns:
        RenamedFields: The PDFs, the new keys of their fields, and the names
            that collided.
    """
    taken = set()
    for stream in streams:
        if stream:
            taken |= _get_reserved(PdfReader(BytesIO(stream)))
    names = _Names(taken)

    tops: Set[str] = set()
    keys: Set[str] = set()
    result = RenamedFields([], [], [], [])
    for stream in streams:
        collided: List[str] = []
        unrenamable: List[str] = []
        renamed = stream
        new_keys = {}
        if stream:
            writer = PdfWriter(BytesIO(stream))
            parts = _find_collisions(
                writer, tops, keys, use_full_widget_name, collided, unrenamable
            )
            if rename and parts:
                _replace(writer, {part: names.give(part) for part in parts})
                with BytesIO() as f:
                    writer.write(f)
                    renamed = f.getvalue()

            tops |= {_get_name(field) for field in _get_tops(writer)}
            new_keys = {
                position: key
                for position, key, _ in get_keyed_widgets(
                    writer.pages, use_full_widget_name
                )
            }
            keys |= {key for key in new_keys.values() if key}

        result.streams.append(renamed)
        result.names.append(
            {
                key: new_keys[position]
                for key, position in get_widget_positions(
                    stream, use_full_widget_name
                ).items()
            }
        )
        result.collisions.append(collided)
        result.unrenamable.append(unrenamable)

    return result


def _get_name(field: DictionaryObject) -> str:
    """
    Gets the name of a field.

    Args:
        field (DictionaryObject): The field.

    Returns:
        str: Its name (`/T`), or `""` when it has none.
    """
    name = get_entry(field, T)
    return "" if name is None else str(name)


def _get_page_widgets(pages: Sequence) -> List[DictionaryObject]:
    """
    Gets the widget annotations of a PDF's pages.

    Args:
        pages (Sequence): The pages, such as a `PdfWriter`'s.

    Returns:
        List[DictionaryObject]: The annotations whose `/Subtype` is `/Widget`,
            in page order.
    """
    return [
        annot
        for page in pages
        for annot in (each.get_object() for each in get_array(page, Annots))
        if isinstance(annot, DictionaryObject) and get_entry(annot, Subtype) == Widget
    ]


def _get_reserved(pdf: PdfReader | PdfWriter) -> Set[str]:
    """
    Gets the names that a new name of a field can't be.

    A new name has no periods, and replaces a part between periods of field
    names, so it is a part between periods of every key and name it is in.
    The parts between periods of the name of each field, as `_get_fields`
    finds them, and of each full key are taken, such as `a-1` and `x` of a
    field named `a-1.x`, so a key or name with a new name that none of them
    is, such as `a-2.x`, can't be one that a PDF has, even when names have
    periods. Renaming a PDF's fields adds only new names as parts, so the
    names of the PDFs before renaming are enough.

    Args:
        pdf (PdfReader | PdfWriter): The PDF.

    Returns:
        Set[str]: The names.
    """
    result = set()
    for name in [_get_name(field) for field in _get_fields(pdf) if has_name(field)] + [
        key for _, key, _ in get_keyed_widgets(pdf.pages, True)
    ]:
        result.update(name.split("."))

    return result


def _get_fields(pdf: PdfReader | PdfWriter) -> List[DictionaryObject]:
    """
    Gets the fields and widgets of a PDF.

    These are the fields in the AcroForm's `/Fields` and below them, and the
    widgets on the pages and the fields above them, each once.

    Args:
        pdf (PdfReader | PdfWriter): The PDF.

    Returns:
        List[DictionaryObject]: The fields and widgets.
    """
    acroform = get_dictionary(pdf.root_object, AcroForm)
    pending = list(get_array(acroform, Fields)) if acroform is not None else []
    pending.extend(_get_page_widgets(pdf.pages))

    result = []
    seen = set()
    while pending:
        obj = pending.pop().get_object()
        if not isinstance(obj, DictionaryObject) or id(obj) in seen:
            continue
        seen.add(id(obj))
        result.append(obj)
        pending.extend(get_array(obj, Kids))
        parent = get_dictionary(obj, Parent)
        if parent is not None:
            pending.append(parent)

    return result


def _get_tops(writer: PdfWriter) -> List[DictionaryObject]:
    """
    Gets the outermost fields of a PDF that have a name.

    These are the root fields with a name, and, below a root field without
    one, the outermost fields with one, in order. The root fields are those of
    the widgets on the pages, in page order, as `read()` lists them in the
    AcroForm's `/Fields`, followed by the other fields there, since the PDF a
    wrapper stores, such as that of a page `pages` gives, can lack them.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        List[DictionaryObject]: The fields.
    """
    pending = [_get_root(widget) for widget in _get_page_widgets(writer.pages)]
    acroform = get_dictionary(writer.root_object, AcroForm)
    if acroform is not None:
        pending.extend(get_array(acroform, Fields))

    result = []
    seen = set()
    while pending:
        obj = pending.pop(0).get_object()
        if not isinstance(obj, DictionaryObject) or id(obj) in seen:
            continue
        seen.add(id(obj))
        if get_entry(obj, T) is not None:
            result.append(obj)
        else:
            pending[0:0] = get_array(obj, Kids)

    return result


def _get_root(widget: DictionaryObject) -> DictionaryObject:
    """
    Gets the root field of a widget.

    The `/Parent` chain is followed until a field without a parent, or one
    reached a second time in a cycle.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        DictionaryObject: The root field, which is the widget when it has no
            parent.
    """
    field = widget
    seen = {id(field)}
    while (parent := get_dictionary(field, Parent)) is not None and id(
        parent
    ) not in seen:
        seen.add(id(parent))
        field = parent

    return field


def _first_part(name: str) -> str:
    """
    Gets the first part between periods of a name or key that isn't empty.

    Args:
        name (str): The name or key, such as `.x`.

    Returns:
        str: The part, such as `x`, or `""` when the name has only periods,
            such as `.`, or is empty.
    """
    return next((part for part in name.split(".") if part), "")


def _get_starts(keys: Sequence[str], names: Dict[str, None]) -> Set[str]:
    """
    Gets the names that are the start of a key.

    Only the names are kept, rather than every start of every key, which
    together grow quadratically with the parts of a key.

    Args:
        keys (Sequence[str]): The keys.
        names (Dict[str, None]): The names.

    Returns:
        Set[str]: The names that are a key, or the part of one before a
            period, as `a` and `a.x` are of `a.x.y`.
    """
    result = set()
    for key in keys:
        end = len(key)
        while end >= 0:  # the key, then each start before a period
            if key[:end] in names:
                result.add(key[:end])
            end = key.rfind(".", 0, end)

    return result


def _find_collisions(
    writer: PdfWriter,
    tops: Set[str],
    keys: Set[str],
    use_full_widget_name: bool,
    collided: List[str],
    unrenamable: List[str],
) -> List[str]:
    """
    Finds the fields of a PDF whose names collide with an earlier PDF's.

    A key collides when an earlier PDF has it, and an outermost field when an
    earlier PDF has one with its name. The part to replace of a colliding key
    or name is its first part between periods that isn't empty, which is the
    whole name without periods. A colliding key or name with only periods,
    such as `.`, has no part to replace. Which names are reported doesn't
    depend on the parts to replace: a colliding outermost field's name is
    left out only when it is the start of a colliding key, as `a` is of
    `a.x`, since the key names it.

    Args:
        writer (PdfWriter): The PDF.
        tops (Set[str]): The names of the outermost fields of earlier PDFs.
        keys (Set[str]): The keys of the fields of earlier PDFs.
        use_full_widget_name (bool): Whether the keys are full names.
        collided (List[str]): Where to add the keys that collide, in page
            order, followed by the names of the outermost fields that
            collide and aren't the start of one of these keys.
        unrenamable (List[str]): Where to add the colliding keys and names
            with only periods.

    Returns:
        List[str]: The parts to replace, in the order they are found.
    """
    colliding: Dict[str, None] = {}  # the parts to replace, in order
    for _, key, _ in get_keyed_widgets(writer.pages, use_full_widget_name):
        if key not in keys or key in collided:
            continue
        collided.append(key)
        part = _first_part(key)
        if part:
            colliding[part] = None
        else:
            unrenamable.append(key)
    roots: Dict[str, None] = {}  # the colliding outermost names, in order
    for field in _get_tops(writer):
        name = _get_name(field)
        if name and name in tops:
            roots[name] = None
    starts = _get_starts(collided, roots) if roots else set()
    for name in roots:
        if name not in starts:
            collided.append(name)
        part = _first_part(name)
        if part:
            colliding[part] = None
        elif name not in unrenamable:
            unrenamable.append(name)

    return list(colliding)


def _replace(writer: PdfWriter, new_names: Dict[str, str]) -> None:
    """
    Replaces parts of the names of the fields of a PDF.

    Each part is replaced by its new name wherever it is a part between
    periods of the name of a field of the PDF. Every key then changes by the
    same replacement of its parts, with names that no PDF has, so the fields
    that a key reaches keep one key, whichever fields make it up, distinct
    keys stay distinct, and no key is an earlier PDF's.

    Args:
        writer (PdfWriter): The PDF.
        new_names (Dict[str, str]): The new name of each part to replace.
    """
    for field in _get_fields(writer):
        name = _get_name(field)
        renamed = ".".join(new_names.get(part, part) for part in name.split("."))
        if has_name(field) and renamed != name:
            field[NameObject(T)] = TextStringObject(renamed)
