# -*- coding: utf-8 -*-
"""
Renames the fields of PDFs that are merged, so that their names don't collide.

`PdfArray.merge` merges the PDFs that `rename_collisions` returns. A field of a
PDF collides when an earlier PDF has its key, an outermost field with its name,
or a field with its full name. The first part between periods of a colliding key
or name that isn't empty, such as `a` of `a.x`, is then replaced by `<part>-<n>`
wherever it is a part of a field name of the PDF. `n` counts the PDFs that rename
the part, so the first of them gets `<part>-1` and the next `<part>-2`, skipping
a new name that is already a part of a name or key of a PDF.

A slice of a `PdfArray`, such as pages of one form, is compared by the keys and
full names of its widgets only, since its pages can share an outermost field,
and only the names of the fields that collide are replaced.

Form actions that name a renamed field get its new name.

The fonts of the PDFs are renamed too when their names collide, as `FontNames`
describes, so each field keeps its font.
"""

from io import BytesIO
from typing import (
    Container,
    Dict,
    Iterable,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Set,
)

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from .constants import AcroForm, Fields, Kids, Parent, T
from .field_tree import (
    get_fields,
    get_full_name,
    get_page_widgets,
    keep_action_targets,
)
from .merge_fonts import FontNames, KeptFonts, rename_undecodable_fonts
from .patterns import get_widget_field, get_widget_key, update_annotation_name
from .template import get_keyed_widgets, get_widget_positions
from .utils import get_array, get_dictionary, get_entry, has_name


class RenamedFields(NamedTuple):
    """
    The PDFs that `rename_collisions` returns, with what it renamed.

    Attributes:
        streams (List[bytes]): Each PDF, with its fields and fonts renamed. A
            PDF that doesn't change is the one given.
        names (List[dict]): For each PDF, the key of each of its fields after
            renaming, by its key before.
        collisions (List[List[str]]): For each PDF, the colliding keys and
            names, as `_Collisions` reports them.
        unrenamable (List[List[str]]): For each PDF, the colliding names and
            keys that have no part to rename, such as `.`, which only has
            periods.
        fonts (List[Dict[str, str]]): For each PDF, the new name of each font
            that was renamed, by its name before.
    """

    streams: List[bytes]
    names: List[dict]
    collisions: List[List[str]]
    unrenamable: List[List[str]]
    fonts: List[Dict[str, str]]


class _Earlier(NamedTuple):
    """
    The names of the fields of the PDFs before one.

    Attributes:
        keys (Set[str]): The keys of the fields.
        tops (Set[str]): The names of the outermost fields.
        full_names (Set[str]): The full names of the fields, as
            `_get_full_names` gives them.
    """

    keys: Set[str]
    tops: Set[str]
    full_names: Set[str]


class _Collisions(NamedTuple):
    """
    The fields of a PDF that collide with an earlier PDF's.

    Attributes:
        reported (List[str]): The colliding keys, in page order, followed by
            the colliding outermost names that aren't the start of one of
            them, as `a` is of `a.x`, since the key names it, and the
            colliding full names that neither of them names.
        unrenamable (List[str]): The colliding keys and names with only
            periods, such as `.`, which have no part to replace.
        parts (List[str]): The parts to replace, in the order they are found.
        full_names (List[str]): When only widgets are compared, the colliding
            full names of widgets whose keys don't collide.
    """

    reported: List[str]
    unrenamable: List[str]
    parts: List[str]
    full_names: List[str]


class _Names:
    """
    The names that renaming gives, `<name>-<n>`, each unique.

    Attributes:
        streams (Sequence[bytes]): The PDFs before renaming.
        taken (Optional[Set[str]]): The names that renaming doesn't give: the
            parts of the names and keys of the PDFs, as `_get_reserved` gives
            them, and the names given. None until a name is first given,
            since reading them takes another pass over every PDF.
        counts (Dict[str, int]): The next `n` for each name.
    """

    def __init__(self, streams: Sequence[bytes]) -> None:
        """
        Initializes the names.

        Args:
            streams (Sequence[bytes]): The PDFs before renaming. An empty one
                has no names.
        """
        super().__init__()
        self.streams = streams
        self.taken: Optional[Set[str]] = None
        self.counts: Dict[str, int] = {}

    def give(self, name: str) -> str:
        """
        Gives the next name for a part of field names.

        Args:
            name (str): The part.

        Returns:
            str: `<name>-<n>`, with the smallest `n` that is at least the
                one given last for the name plus one, and that isn't taken.
        """
        taken = self.taken
        if taken is None:
            taken = self.taken = set()
            for stream in self.streams:
                if stream:
                    taken.update(_get_reserved(PdfReader(BytesIO(stream))))

        number = self.counts.get(name, 1)
        while f"{name}-{number}" in taken:
            number += 1
        self.counts[name] = number + 1
        result = f"{name}-{number}"
        taken.add(result)
        return result


def rename_collisions(
    streams: Sequence[bytes],
    use_full_widget_name: bool,
    rename: bool,
    widgets_only: bool = False,
) -> RenamedFields:
    """
    Renames the fields of PDFs whose names collide with an earlier PDF's.

    The PDFs are taken in order, and their keys are full names when
    `use_full_widget_name` is. Each PDF is compared with the earlier PDFs, as
    renamed, as `_find_collisions` describes. The parts it finds get new names
    from `_Names` and are replaced as `_replace` describes, so keys and
    outermost names of different PDFs differ in the merged PDF. A field
    without a name, keyed None or `""`, keeps it.

    Without renaming, the field names and keys are unchanged, and each PDF is
    compared with the earlier PDFs as given, so every collision is reported,
    even one that renaming an earlier PDF would avoid.

    With `widgets_only`, only the keys and full names of the widgets are
    compared, so outermost names can be the same in different PDFs, and only
    the fields that collide are renamed, as `_replace_widgets` describes.

    When two or more PDFs aren't empty, `FontNames` also changes each of them
    so that its fields keep their fonts, even without renaming fields.

    Args:
        streams (Sequence[bytes]): The PDFs, in merge order. An empty one has no
            fields.
        use_full_widget_name (bool): Whether the keys are full names.
        rename (bool): Whether to rename the colliding fields.
        widgets_only (bool): Whether to compare only widgets. Defaults to False.

    Returns:
        RenamedFields: The PDFs, the new keys of their fields, the names that
            collided, and the new names of their fonts.
    """
    names = _Names(streams)
    font_names = FontNames()
    several = sum(1 for stream in streams if stream) > 1
    earlier = _Earlier(set(), set(), set())
    result = RenamedFields([], [], [], [], [])
    for stream in streams:
        collisions = _Collisions([], [], [], [])
        fonts = KeptFonts({}, False)
        renamed = stream
        new_keys = {}
        if stream:
            writer = PdfWriter(BytesIO(stream))
            if several:
                renamed = rename_undecodable_fonts(stream, writer)
                if renamed is not stream:
                    writer = PdfWriter(BytesIO(renamed))
                fonts = font_names.keep(writer)
            collisions = _find_collisions(
                writer, earlier, use_full_widget_name, widgets_only
            )
            renames = rename and bool(collisions.reported or collisions.full_names)
            if renames:
                with keep_action_targets(writer):
                    if widgets_only:
                        _replace_widgets(
                            writer, collisions, names, use_full_widget_name
                        )
                    else:
                        _replace(
                            writer,
                            {part: names.give(part) for part in collisions.parts},
                        )
            if renames or fonts.changed:
                with BytesIO() as f:
                    writer.write(f)
                    renamed = f.getvalue()

            new_keys = dict(get_keyed_widgets(writer.pages, use_full_widget_name))
            earlier.keys.update(key for key in new_keys.values() if key)
            earlier.tops.update(_get_name(field) for field in _get_tops(writer))
            earlier.full_names.update(_get_full_names(writer, widgets_only))

        result.streams.append(renamed)
        result.names.append(
            {
                key: new_keys[position]
                for key, position in get_widget_positions(
                    stream, use_full_widget_name
                ).items()
            }
        )
        result.collisions.append(collisions.reported)
        result.unrenamable.append(collisions.unrenamable)
        result.fonts.append(fonts.renamed)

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


def _get_reserved(pdf: PdfReader | PdfWriter) -> Set[str]:
    """
    Gets the names that a new name of a field can't be.

    These are the parts between periods of the name of each field, as
    `get_fields` finds them, and of each full key, such as `a-1` and `x` of a
    field named `a-1.x`. A new name has no periods and replaces a part of field
    names, so a key or name with a new name that isn't one of them, such as
    `a-2.x`, can't be one that a PDF has. Renaming adds only new names as
    parts, so the parts before renaming are enough.

    Args:
        pdf (PdfReader | PdfWriter): The PDF.

    Returns:
        Set[str]: The names.
    """
    result = set()
    for name in [_get_name(field) for field in get_fields(pdf) if has_name(field)] + [
        key for _, key in get_keyed_widgets(pdf.pages, True)
    ]:
        result.update(name.split("."))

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
    pending = [_get_root(widget) for widget in get_page_widgets(writer.pages)]
    acroform = get_dictionary(writer.root_object, AcroForm)
    if acroform is not None:
        pending.extend(get_array(acroform, Fields))
    pending.reverse()  # a stack, whose last item is taken first

    result = []
    seen = set()
    while pending:
        obj = pending.pop().get_object()
        if not isinstance(obj, DictionaryObject) or id(obj) in seen:
            continue
        seen.add(id(obj))
        if get_entry(obj, T) is not None:
            result.append(obj)
        else:
            pending.extend(reversed(get_array(obj, Kids)))

    return result


def _get_full_names(writer: PdfWriter, widgets_only: bool) -> List[str]:
    """
    Gets the full names of the fields of a PDF.

    These are the full keys of its widgets, and the fully qualified names of
    all its fields, as `get_fields` finds them, which differ when a `/Parent`
    chain has a field without a name.

    Args:
        writer (PdfWriter): The PDF.
        widgets_only (bool): Whether to leave out the names of fields.

    Returns:
        List[str]: The names, without empty ones.
    """
    names = [key for _, key in get_keyed_widgets(writer.pages, True)]
    if not widgets_only:
        names.extend(get_full_name(field) for field in get_fields(writer))

    return [name for name in names if name]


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


def _get_starts(keys: Iterable[str], names: Container[str]) -> Set[str]:
    """
    Gets the names that are the start of a key.

    Only the names are kept, rather than every start of every key, which
    together grow quadratically with the parts of a key.

    Args:
        keys (Iterable[str]): The keys.
        names (Container[str]): The names.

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
    writer: PdfWriter, earlier: _Earlier, use_full_widget_name: bool, widgets_only: bool
) -> _Collisions:
    """
    Finds the fields of a PDF whose names collide with an earlier PDF's.

    A key collides when an earlier PDF has it, an outermost field when an
    earlier PDF has one with its name, and a field when an earlier PDF has its
    full name. Full names can collide without the others when a name has a
    period, such as `a.b` and the full name of `b` below `a`. The part to
    replace of each is its first part between periods that isn't empty, which
    is the whole name without periods. A key or name with only periods, such
    as `.`, has none.

    With `widgets_only`, only the keys and full names of widgets are compared, and
    the parts to replace aren't needed.

    Args:
        writer (PdfWriter): The PDF.
        earlier (_Earlier): The names of the fields of earlier PDFs.
        use_full_widget_name (bool): Whether the keys are full names.
        widgets_only (bool): Whether to compare only widgets.

    Returns:
        _Collisions: The colliding keys and names, and the parts to replace.
    """
    collided: Dict[str, None] = {}  # the colliding keys, in page order
    full: Dict[str, None] = {}  # the other colliding full names, in order
    for (_, key), (_, full_name) in zip(
        get_keyed_widgets(writer.pages, use_full_widget_name),
        get_keyed_widgets(writer.pages, True),
        strict=True,
    ):
        if key in earlier.keys:
            collided[key] = None
        elif widgets_only and key and full_name in earlier.full_names:
            full[full_name] = None
    if widgets_only:
        return _Collisions(list(collided), [], [], list(full))

    roots: Dict[str, None] = {}  # the colliding outermost names, in order
    for field in _get_tops(writer):
        name = _get_name(field)
        if name and name in earlier.tops:
            roots[name] = None
    starts = _get_starts(collided, roots) if roots else set()
    # a full name below a colliding outermost name is renamed with it
    for name in _get_full_names(writer, widgets_only=False):
        if (
            name in earlier.full_names
            and name not in collided
            and not _get_starts([name], roots)
        ):
            full[name] = None

    parts: Dict[str, None] = {}
    unrenamable: Dict[str, None] = {}
    for name in [*collided, *roots, *full]:
        part = _first_part(name)
        if part:
            parts[part] = None
        else:
            unrenamable[name] = None

    return _Collisions(
        [*collided, *(name for name in roots if name not in starts), *full],
        list(unrenamable),
        list(parts),
        [],
    )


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
    for field in get_fields(writer):
        name = _get_name(field)
        renamed = ".".join(new_names.get(part, part) for part in name.split("."))
        if has_name(field) and renamed != name:
            field[NameObject(T)] = TextStringObject(renamed)


def _replace_widgets(
    writer: PdfWriter,
    collisions: _Collisions,
    names: _Names,
    use_full_widget_name: bool,
) -> None:
    """
    Replaces the last part of the names of the fields whose widgets collide.

    Only the field that each widget with a colliding key or full name belongs
    to is renamed, so the other fields keep their names, such as those above
    and next to it, or with its key and another full name. The fields of a key
    that are renamed get the same new name, which no PDF has.

    Args:
        writer (PdfWriter): The PDF.
        collisions (_Collisions): The colliding keys and full names.
        names (_Names): Gives the new names.
        use_full_widget_name (bool): Whether the keys are full names.
    """
    keys = set(collisions.reported)
    full_names = set(collisions.full_names)
    new_names: Dict[str, str] = {}
    # every name is read before one is written, since it can change them
    for widget, key, full_name in [
        (
            widget,
            get_widget_key(widget, use_full_widget_name),
            get_widget_key(widget, True),
        )
        for widget in get_page_widgets(writer.pages)
    ]:
        if key in keys or (key and full_name in full_names):
            parts = _get_name(get_widget_field(widget)).split(".")
            if key not in new_names:
                new_names[key] = names.give(key.split(".")[-1])
            update_annotation_name(widget, ".".join([*parts[:-1], new_names[key]]))
