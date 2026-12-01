# -*- coding: utf-8 -*-
"""
Renames the fields of PDFs that are merged, so that their names don't collide.

`PdfArray.merge_forms` merges the PDFs that `rename_collisions` returns. A
field's name collides when an earlier PDF has a root field with the same name,
or a field with the same key. The later field is renamed `<name>-<n>`, where
`n` counts the fields with the name, so the second is `<name>-1` and the third
`<name>-2`, skipping a name that a PDF already has.
"""

from io import BytesIO
from typing import Dict, List, NamedTuple, Sequence, Set

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from .constants import AcroForm, Annots, Fields, Kids, Parent, Subtype, T, Widget
from .patterns import get_key_field
from .template import get_keyed_widgets, get_widget_positions
from .utils import get_array, get_dictionary, get_entry


class RenamedFields(NamedTuple):
    """
    The PDFs that `rename_collisions` returns, with what it renamed.

    Attributes:
        streams (List[bytes]): Each PDF, with its fields renamed. A PDF whose
            fields keep their names is the one given.
        names (List[dict]): For each PDF, the key of each of its fields after
            renaming, by its key before.
        collisions (List[List[str]]): For each PDF, the root names and keys
            that an earlier PDF has, in the order they are found.
    """

    streams: List[bytes]
    names: List[dict]
    collisions: List[List[str]]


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
            taken (Set[str]): The names of the fields of the PDFs.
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
                one given last for the name plus one, and that no PDF has.
        """
        number = self.counts.get(name, 1)
        while f"{name}-{number}" in self.taken:
            number += 1
        self.counts[name] = number + 1
        result = f"{name}-{number}"
        self.taken.add(result)
        return result


def rename_collisions(
    streams: Sequence[bytes], modes: Sequence[bool], use_full_widget_name: bool
) -> RenamedFields:
    """
    Renames the fields of PDFs whose names collide with an earlier PDF's.

    The PDFs are taken in order. A root field, or the outermost field with a
    name below root fields without one, is renamed when an earlier PDF has
    one with its name, so every full name stays unique; the field's own fields
    move with it. Then each field whose key, as `use_full_widget_name` makes
    it, is still the key of a field of an earlier PDF is renamed: its own name
    without full names, and the outermost name of its key with them. Fields of
    a PDF with the same name get the same new name. A field without a name,
    keyed None or `""`, keeps it.

    Args:
        streams (Sequence[bytes]): The PDFs, in merge order. An empty one has no
            fields.
        modes (Sequence[bool]): Whether each PDF's keys are full names, for
            the keys `names` maps from.
        use_full_widget_name (bool): Whether the keys of the merged PDF are full
            names, for the keys that collide and that `names` maps to.

    Returns:
        RenamedFields: The PDFs, the new keys of their fields, and the names
            that collided.
    """
    taken = set()
    for stream in streams:
        if stream:
            taken |= _get_field_names(PdfReader(BytesIO(stream)))
    names = _Names(taken)

    tops: Set[str] = set()
    keys: Set[str] = set()
    result = RenamedFields([], [], [])
    for stream, mode in zip(streams, modes, strict=True):
        collided: List[str] = []
        renamed = stream
        new_keys = {}
        if stream:
            writer = PdfWriter(BytesIO(stream))
            changed = _rename_tops(writer, tops, names, collided)
            changed = (
                _rename_keys(writer, keys, use_full_widget_name, names, collided)
                or changed
            )
            if changed:
                with BytesIO() as f:
                    writer.write(f)
                    renamed = f.getvalue()

            tops |= {str(get_entry(field, T)) for field in _get_tops(writer)}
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
                for key, position in get_widget_positions(stream, mode).items()
            }
        )
        result.collisions.append(collided)

    return result


def _get_field_names(reader: PdfReader) -> Set[str]:
    """
    Gets the names of the fields of a PDF.

    These are the fields in the AcroForm's `/Fields` and below them, and the
    widgets on the pages and the fields above them.

    Args:
        reader (PdfReader): The PDF.

    Returns:
        Set[str]: The names.
    """
    acroform = get_dictionary(reader.root_object, AcroForm)
    pending = list(get_array(acroform, Fields)) if acroform is not None else []
    for page in reader.pages:
        pending.extend(
            annot
            for annot in get_array(page, Annots)
            if isinstance(annot.get_object(), DictionaryObject)
            and get_entry(annot.get_object(), Subtype) == Widget
        )

    result = set()
    seen = set()
    while pending:
        obj = pending.pop().get_object()
        if not isinstance(obj, DictionaryObject) or id(obj) in seen:
            continue
        seen.add(id(obj))
        name = get_entry(obj, T)
        if name is not None:
            result.add(str(name))
        pending.extend(get_array(obj, Kids))
        parent = get_dictionary(obj, Parent)
        if parent is not None:
            pending.append(parent)

    return result


def _get_tops(writer: PdfWriter) -> List[DictionaryObject]:
    """
    Gets the outermost fields of a PDF that have a name.

    These are the root fields in the AcroForm's `/Fields` with a name, and,
    below a root field without one, the outermost fields with one, in order.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        List[DictionaryObject]: The fields.
    """
    acroform = get_dictionary(writer.root_object, AcroForm)
    pending = list(get_array(acroform, Fields)) if acroform is not None else []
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


def _rename_tops(
    writer: PdfWriter, tops: Set[str], names: _Names, collided: List[str]
) -> bool:
    """
    Renames the outermost fields with a name that an earlier PDF has.

    Args:
        writer (PdfWriter): The PDF.
        tops (Set[str]): The names of the outermost fields of earlier PDFs.
        names (_Names): The names renaming gives.
        collided (List[str]): Where to add the names that collide.

    Returns:
        bool: Whether a field was renamed.
    """
    new_names = {}
    for field in _get_tops(writer):
        name = str(get_entry(field, T))
        if not name or name not in tops:
            continue
        if name not in new_names:
            new_names[name] = names.give(name)
            collided.append(name)
        field[NameObject(T)] = TextStringObject(new_names[name])

    return bool(new_names)


def _rename_keys(
    writer: PdfWriter,
    keys: Set[str],
    use_full_widget_name: bool,
    names: _Names,
    collided: List[str],
) -> bool:
    """
    Renames the fields whose keys are keys of fields of earlier PDFs.

    The field renamed is the one whose name is the outermost part of the
    key, as `get_key_field` gives it, and each is renamed once.

    Args:
        writer (PdfWriter): The PDF.
        keys (Set[str]): The keys of the fields of earlier PDFs.
        use_full_widget_name (bool): Whether the keys are full names.
        names (_Names): The names renaming gives.
        collided (List[str]): Where to add the keys that collide.

    Returns:
        bool: Whether a field was renamed.
    """
    new_names = {}
    renamed = set()
    for _, key, annot in get_keyed_widgets(writer.pages, use_full_widget_name):
        if not key or key not in keys:
            continue
        field = get_key_field(annot, use_full_widget_name)
        if field is None or id(field) in renamed:
            continue
        renamed.add(id(field))
        if key not in new_names:
            new_names[key] = names.give(str(get_entry(field, T)))
            collided.append(key)
        field[NameObject(T)] = TextStringObject(new_names[key])

    return bool(renamed)
