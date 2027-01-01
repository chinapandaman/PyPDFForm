"""
Change the names of form fields: apply the key updates that
`update_widget_key` queues, checking that each field gets one new name.
"""

from typing import NamedTuple, cast

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject

from ..backends.pypdf.adapter import edit_pdf, write_pdf
from ..core.errors import InvalidInputValueError, quote_key
from ..core.pdf_names import Annots
from ..model.widgets import WidgetType
from ..model.widgets.radio import Radio
from ..pdf.fields.actions import keep_action_targets
from ..pdf.fields.graph import FieldGraph
from ..pdf.fields.keys import get_widget_field, get_widget_key, update_annotation_name
from ..pdf.fields.types import get_widget_type


class KeyUpdate(NamedTuple):
    """
    A rename queued by `PdfWrapper.update_widget_key`, made by `update_widget_keys`.

    Attributes:
        old_key (str): The key of the widget to rename.
        new_key (str): Its new key.
        widget_index (int): Which widget with the key to rename, counted as
            `count_widget_occurrences` counts them. A radio group ignores it.
    """

    old_key: str
    new_key: str
    widget_index: int


class _Rename(NamedTuple):
    """
    A widget that a queued rename matches.

    Attributes:
        annot (DictionaryObject): The widget.
        position (int): The position of its rename in the queue.
        update (KeyUpdate): Its rename.
        widget_index (int | None): Its occurrence index among the widgets
            with its key, or None for a radio group's option.
        kind (type): Its middleware type.
    """

    annot: DictionaryObject
    position: int
    update: KeyUpdate
    widget_index: int | None
    kind: type


def update_widget_keys(
    template: bytes,
    widgets: dict[str | None, WidgetType],
    updates: list[KeyUpdate],
) -> tuple[bytes, list[tuple[str, str, type]]]:
    """
    Updates the keys of widgets in a PDF template.

    This function makes the queued renames of widgets in a PDF template.
    Non-radio widgets use the occurrence index to disambiguate duplicate
    field names, so each widget of a key can be given its own new key. Radio
    widgets update every option of the radio group, as
    `_apply_widget_key_updates` describes. Form actions that name a renamed
    field get its new name, as `keep_action_targets` describes.

    Args:
        template (bytes): The PDF template to update.
        widgets (dict[str | None, WidgetType]): A dictionary of widgets in the template.
        updates (list[KeyUpdate]): The queued renames, in the order they
            were queued.

    Returns:
        tuple[bytes, list[tuple[str, str, type]]]: The updated PDF template as
            a byte stream, and the renames made, as `_apply_widget_key_updates`
            gives them.

    Raises:
        InvalidInputError: If widgets of one field would be given different
            new keys, as `_apply_widget_key_updates` describes. It is also a
            `ValueError`.
    """
    out = edit_pdf(template)

    with keep_action_targets(out, FieldGraph.discover(out)):
        renamed = _apply_widget_key_updates(out, widgets, updates)

    return write_pdf(out), renamed


def _apply_widget_key_updates(
    writer: PdfWriter,
    widgets: dict[str | None, WidgetType],
    updates: list[KeyUpdate],
) -> list[tuple[str, str, type]]:
    """
    Applies queued widget key updates to matching annotations.

    The update queue is converted into a lookup keyed by old widget name and
    occurrence index, so each widget of a key can be renamed, and the last
    update queued for a key and index is applied. A radio group ignores the
    index, so the last update queued for its key is applied. Each annotation
    is then checked against that lookup as pages are traversed.
    Only annotations that `get_widget_type` reads as widgets, as
    `build_widgets` does, are renamed or counted, so another annotation with
    the same `/T`, such as a note, keeps its title.
    Non-radio widgets honor the requested occurrence index, counted among
    every widget with the key, as `count_widget_occurrences` counts them, so
    the widget renamed can be of another type than the one the key gives
    access to. When the key gives access to a radio group, every option of
    the group is renamed, but a field of another type with the key, such as a
    checkbox with the short name of the group, keeps it, as for filling.
    A name is written to the widget's field, as `update_annotation_name`
    does, so widgets of one field that different indices select, such as the
    kids of a named field, must get the same new key, as
    `_check_one_key_per_field` describes.
    Every annotation is matched by its key before any name is written, so a
    field whose name a widget's rename already changed, such as the parent of
    a radio group's options, is renamed once, and fields can swap their keys.

    Args:
        writer (PdfWriter): The PDF writer object.
        widgets (dict[str | None, WidgetType]): A dictionary of widgets in the template.
        updates (list[KeyUpdate]): The queued renames, in the order they
            were queued.

    Returns:
        list[tuple[str, str, type]]: The old key, the new key, and the
            middleware type of the widgets renamed, for each update that
            renames widgets, in the order the updates were queued. The type
            can differ from the type of the widget the old key gives access to.

    Raises:
        InvalidInputError: If updates of different indices of a key give
            widgets of one field different new keys. Nothing is written. It
            is also a `ValueError`.
    """
    lookup: dict[str, dict[int | None, int]] = {}
    for position, update in enumerate(updates):
        # a radio group renames all its options, whatever the index
        index = (
            None
            if isinstance(widgets.get(update.old_key), Radio)
            else update.widget_index
        )
        lookup.setdefault(update.old_key, {})[index] = position
    renames = _find_renames(writer, widgets, updates, lookup)
    _check_one_key_per_field(renames)

    # written once every key is read, since widgets can share the field whose
    # name is written, such as a radio group's options
    for rename in renames:
        update_annotation_name(rename.annot, rename.update.new_key)

    kinds = {rename.position: rename.kind for rename in renames}
    return [(updates[i].old_key, updates[i].new_key, kinds[i]) for i in sorted(kinds)]


def _find_renames(
    writer: PdfWriter,
    widgets: dict[str | None, WidgetType],
    updates: list[KeyUpdate],
    lookup: dict[str, dict[int | None, int]],
) -> list[_Rename]:
    """
    Matches the widgets of a PDF with queued renames, in page order.

    Args:
        writer (PdfWriter): The PDF writer object.
        widgets (dict[str | None, WidgetType]): A dictionary of widgets in the template.
        updates (list[KeyUpdate]): The queued renames, in the order they
            were queued.
        lookup (dict[str, dict[int | None, int]]): The position of the
            last rename queued for each old key and occurrence index, with
            None for a radio group.

    Returns:
        list[_Rename]: The widgets that renames match, as
            `_apply_widget_key_updates` describes.
    """
    trackers = {}
    renames = []
    for page in writer.pages:
        for annot in page.get(Annots, []):
            annot = cast("DictionaryObject", annot.get_object())
            key = get_widget_key(annot, False)
            if key not in lookup:
                continue

            # a note with the same /T is no widget, so it isn't an occurrence
            kind = get_widget_type(annot)
            widget = widgets.get(key)
            if kind is None or widget is None:
                continue

            trackers[key] = trackers.get(key, -1) + 1
            rename = _match_rename(kind, widget, trackers[key], lookup[key])
            if rename is not None:
                position, index = rename
                renames.append(_Rename(annot, position, updates[position], index, kind))
    return renames


def _match_rename(
    kind: type,
    widget: WidgetType,
    index: int,
    positions: dict[int | None, int],
) -> tuple[int, int | None] | None:
    """
    Matches a widget with the rename queued for its key and occurrence index.

    Args:
        kind (type): The middleware type of the widget annotation.
        widget (WidgetType): The widget its key gives access to.
        index (int): The annotation's occurrence index among the widgets
            with its key.
        positions (dict[int | None, int]): The position of the last rename
            queued for its key, by occurrence index, with None for a radio
            group.

    Returns:
        tuple[int, int | None] | None: The rename's position and the
            index it was queued for, or None when no rename matches.
    """
    if isinstance(widget, Radio):
        # only the group's options, not a field of another type
        if kind is not Radio:
            return None
        return positions[None], None
    if index not in positions:
        return None
    return positions[index], index


def _check_one_key_per_field(renames: list[_Rename]) -> None:
    """
    Checks that the renames of each field give it one new key.

    A name is written to the widget's field, as `update_annotation_name`
    does, so when updates of different indices select widgets of one field,
    such as the kids of a named field, only one of their new keys could be
    kept. A field has one key, so such updates are of the same old key.

    Args:
        renames (list[_Rename]): The widgets matched, in page order.

    Raises:
        InvalidInputError: If updates give widgets of one field different new
            keys. It is also a `ValueError`.
    """
    by_field: dict[int, _Rename] = {}
    for rename in renames:
        # dictionaries are recognized by identity, as `get_widget_key` does
        field = id(get_widget_field(rename.annot))
        first = by_field.setdefault(field, rename)
        if rename.update.new_key != first.update.new_key:
            msg = (
                f"{rename.kind.__name__} field {quote_key(rename.update.old_key)} has "
                f"widgets {first.widget_index} and {rename.widget_index} in "
                "one field, so update_widget_key argument 'new_key' can't "
                f"be both {quote_key(first.update.new_key)} and "
                f"{quote_key(rename.update.new_key)}."
            )
            raise InvalidInputValueError(msg)
