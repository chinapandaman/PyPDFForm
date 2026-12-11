# -*- coding: utf-8 -*-
"""
Module for maintaining the AcroForm field tree.

It removes form fields by key from page annotations, the field tree, the
calculation order, and the form actions that name them, lists the keys that
removal can match, and detaches fields and widgets from the tree. While fields
are renamed, it keeps the form actions that name them in sync. It also shares widget annotations and parent fields stored inline, as earlier versions
of PyPDFForm could save them, with their copies in the field tree, so that a
page and the field tree refer to one object.
"""

import math
import struct
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from io import BytesIO
from itertools import repeat
from typing import Dict, List, NamedTuple, Optional, TypeGuard, cast

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    TextStringObject,
)

from .constants import (
    AA,
    CO,
    INCLUDE_EXCLUDE,
    NA,
    NAMED_TARGETS,
    PA,
    A,
    AcroForm,
    Annots,
    Dest,
    Fields,
    Flags,
    Hide,
    Kids,
    Next,
    OpenAction,
    P,
    Parent,
    Rect,
    S,
    Subtype,
    T,
    Type,
    U,
    Widget,
)
from .errors import UnsupportedFeatureValueError, field_label, naming_field
from .patterns import get_widget_key
from .utils import (
    get_array,
    get_dictionary,
    get_entry,
    get_version,
    has_name,
    set_version,
)


def remove_widgets_by_keys(
    pdf: bytes, keys: List[str], use_full_widget_name: bool = False
) -> bytes:
    """
    Removes the form fields with the given keys from a PDF.

    A key matches a widget annotation on a page, or a terminal field anywhere
    in the AcroForm field tree, including fields without a widget on any page,
    using the same key rules as `build_widgets`. Matching widgets, and widgets
    of matching fields, are removed from page `/Annots` arrays, and the other
    annotations keep their references. Matching fields and widgets are then
    detached from the field tree with `detach_field`, and every detached field
    is removed from the AcroForm `/CO` calculation order, which is deleted
    when it becomes empty. Form actions that name detached fields stop naming
    them, as described in `_remove_action_targets`; JavaScript is not changed.
    A field or widget to remove whose `/Parent` chain has a cycle raises a
    `ValueError` before anything is detached, since which fields are below it,
    and would go with it, isn't defined. Other fields in a cycle don't stop
    the removal. When anything was detached, the written PDF is then cloned
    again, so it contains only objects reachable from its trailer: objects
    that only removed fields, widgets, or replaced entries used are dropped,
    while objects other content uses are kept.
    Null entries, such as a null `/CO`, are treated as absent. `get_field_keys`
    lists the keys this function can match. If no keys are provided, the
    original PDF stream is returned unchanged.

    Args:
        pdf (bytes): The PDF stream to remove fields from.
        keys (List[str]): A list of field keys to remove.
        use_full_widget_name (bool): Whether to match fields by their full
            names, including parent names.

    Returns:
        bytes: The updated PDF stream with the matching fields removed.

    Raises:
        UnsupportedFeatureError: If the `/Parent` chain of a field or widget
            to remove has a cycle. The error names the field and is also a
            `ValueError`.
    """
    if not keys:
        return pdf

    key_set = set(keys)
    writer = PdfWriter(BytesIO(pdf))
    acroform = get_dictionary(writer.root_object, AcroForm) or DictionaryObject()
    names = _get_field_names(writer)
    actions = _find_actions(writer.root_object)

    matched = {
        id(field): field
        for field in _get_terminal_fields(acroform)
        if get_widget_key(field, use_full_widget_name) in key_set
    }

    for page in writer.pages:
        annots = get_array(page, Annots)
        page_annots = ArrayObject([])
        for reference in annots:
            annot = reference.get_object()
            if is_widget_annotation(annot) and (
                get_widget_key(annot, use_full_widget_name) in key_set
                or _has_ancestor_in(annot, matched)
            ):
                matched.setdefault(id(annot), annot)
            else:
                page_annots.append(reference)

        if len(page_annots) != len(annots):
            page[NameObject(Annots)] = page_annots

    # every match first, so that a cycle raises before anything is detached
    for each in matched.values():
        with naming_field(field_label(get_widget_key(each, use_full_widget_name))):
            _check_parent_chain(each)

    detached = {}
    for field in matched.values():
        if not _has_ancestor_in(field, matched):
            detached.update((id(each), each) for each in detach_field(writer, field))

    calculation_order = get_array(acroform, CO)
    if calculation_order:
        calculation_order[:] = [
            reference
            for reference in calculation_order
            if not _is_detached(reference.get_object(), detached)
        ]
        if not calculation_order:
            del acroform[CO]

    _remove_action_targets(actions, detached, names - _get_field_names(writer))

    if detached:
        # detached objects are still in the writer, and cloning the written
        # PDF copies only the objects reachable from its trailer
        with BytesIO() as f:
            writer.write(f)
            writer = PdfWriter(BytesIO(f.getvalue()))

    with BytesIO() as f:
        writer.write(f)
        f.seek(0)
        return f.read()


def get_field_keys(pdf: bytes, use_full_widget_name: bool) -> set:
    """
    Gets the keys that `remove_widgets_by_keys` can match in a PDF.

    These are the keys of the terminal fields in the AcroForm field tree and of
    the widget annotations on pages, using the same key rules as
    `build_widgets`. Unlike `build_widgets`, fields without a widget on any
    page and widgets of types PyPDFForm does not support are included.

    Args:
        pdf (bytes): The PDF stream to read.
        use_full_widget_name (bool): Whether to use full names, including
            parent names, as keys.

    Returns:
        set: The keys of the terminal fields and page widgets.
    """
    reader = PdfReader(BytesIO(pdf))
    acroform = get_dictionary(reader.root_object, AcroForm) or DictionaryObject()
    page_widgets = [
        annot
        for page in reader.pages
        for annot in (each.get_object() for each in get_array(page, Annots))
        if is_widget_annotation(annot)
    ]

    return {
        get_widget_key(each, use_full_widget_name)
        for each in _get_terminal_fields(acroform) + page_widgets
    }


def is_widget_annotation(obj: object) -> TypeGuard[DictionaryObject]:
    """
    Checks whether an object is a widget annotation dictionary.

    The field tree and `sync_acroform_fields` both use it, so they treat the
    same page annotations as widgets.

    Args:
        obj (object): A resolved object, such as a page annotation.

    Returns:
        bool: True if `obj` is a dictionary whose `/Subtype`, resolved as
            `get_widget_type` resolves it, is `/Widget`.
    """
    return isinstance(obj, DictionaryObject) and get_entry(obj, Subtype) == Widget


def _get_terminal_fields(acroform: DictionaryObject) -> List[DictionaryObject]:
    """
    Collects the terminal fields of an AcroForm field tree.

    A terminal field has no `/Kids`, or only kids without a name, which are
    its widget annotations; a null `/T` is absent, as `has_name` describes.
    Other fields are walked into, and each object is visited once.

    Args:
        acroform (DictionaryObject): The AcroForm dictionary.

    Returns:
        List[DictionaryObject]: The terminal fields, in tree order.
    """
    result = []
    stack = list(reversed(get_array(acroform, Fields)))
    seen = set()
    while stack:
        field = stack.pop().get_object()
        if isinstance(field, DictionaryObject) and id(field) not in seen:
            seen.add(id(field))
            kids = get_array(field, Kids)
            if any(
                isinstance(kid.get_object(), DictionaryObject)
                and has_name(kid.get_object())
                for kid in kids
            ):
                stack.extend(reversed(kids))
            else:
                result.append(field)

    return result


def _has_ancestor_in(
    obj: DictionaryObject, objects: Dict[int, DictionaryObject]
) -> bool:
    """
    Checks whether any object along the `/Parent` chain of an object is listed.

    Args:
        obj (DictionaryObject): A field or widget annotation.
        objects (Dict[int, DictionaryObject]): Objects keyed by their `id`.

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


def _check_parent_chain(obj: DictionaryObject) -> None:
    """
    Checks that the `/Parent` chain of a field or widget to remove has no cycle.

    Args:
        obj (DictionaryObject): A field or widget annotation.

    Raises:
        UnsupportedFeatureError: If the chain reaches an object a second
            time. It is also a `ValueError`.
    """
    seen = set()
    node: Optional[DictionaryObject] = obj
    while node is not None:
        if id(node) in seen:
            msg = "Cannot remove the field: the /Parent chain of the field has a cycle."
            raise UnsupportedFeatureValueError(msg)
        seen.add(id(node))
        node = get_dictionary(node, Parent)


def _is_detached(obj: object, detached: Dict[int, DictionaryObject]) -> bool:
    """
    Checks whether an object or one of its ancestors was detached.

    Args:
        obj (object): A resolved object, such as a `/CO` entry.
        detached (Dict[int, DictionaryObject]): Detached objects keyed by `id`.

    Returns:
        bool: True if `obj` is a detached field or widget, or a descendant of one.
    """
    return id(obj) in detached or (
        isinstance(obj, DictionaryObject) and _has_ancestor_in(obj, detached)
    )


def _get_field_names(writer: PdfWriter) -> set:
    """
    Gets the fully qualified names of the fields in a PDF.

    These are the names of the fields in the AcroForm field tree, walked from
    the `/Fields` array through `/Kids`, and of the widget annotations on
    pages, including widgets whose field is missing from the tree. A name
    joins the partial names (`/T`) of a field and its ancestors with dots,
    which is how form actions name fields. A `/T` that is not a text string,
    such as a null, is treated as absent. Each object is visited once.

    Args:
        writer (PdfWriter): The PDF writer that owns the pages and field tree.

    Returns:
        set: The fully qualified names of the fields.
    """
    acroform = get_dictionary(writer.root_object, AcroForm) or DictionaryObject()
    result = set()
    stack = [(field, "") for field in get_array(acroform, Fields)]
    seen = set()
    while stack:
        reference, prefix = stack.pop()
        node = reference.get_object()
        if not isinstance(node, DictionaryObject) or id(node) in seen:
            continue
        seen.add(id(node))
        name = get_entry(node, T)
        if isinstance(name, str):
            prefix = f"{prefix}.{name}" if prefix else str(name)
            result.add(prefix)
        stack.extend((kid, prefix) for kid in get_array(node, Kids))

    for page in writer.pages:
        for annot in get_array(page, Annots):
            widget = annot.get_object()
            if is_widget_annotation(widget) and (name := get_full_name(widget)):
                result.add(name)

    return result


def get_page_widgets(pages: Sequence) -> List[DictionaryObject]:
    """
    Gets the widget annotations of a PDF's pages.

    Args:
        pages (Sequence): The pages, such as a `PdfWriter`'s.

    Returns:
        List[DictionaryObject]: The annotations that `is_widget_annotation`
            accepts, in page order.
    """
    return [
        annot
        for page in pages
        for annot in (each.get_object() for each in get_array(page, Annots))
        if is_widget_annotation(annot)
    ]


def get_fields(pdf: PdfReader | PdfWriter) -> List[DictionaryObject]:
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
    pending.extend(get_page_widgets(pdf.pages))

    result: Dict[int, DictionaryObject] = {}
    while pending:
        obj = pending.pop().get_object()
        if isinstance(obj, DictionaryObject) and id(obj) not in result:
            result[id(obj)] = obj
            pending.extend(get_array(obj, Kids))
            parent = get_dictionary(obj, Parent)
            if parent is not None:
                pending.append(parent)

    return list(result.values())


@contextmanager
def keep_action_targets(writer: PdfWriter) -> Iterator[None]:
    """
    Keeps the form actions of a PDF acting on the same fields while its fields are renamed.

    ResetForm and SubmitForm actions name fields in `/Fields`, and Hide
    actions in `/T`, by reference or by fully qualified name. When the block
    ends, a name that a field had before it becomes the field's new name. A
    name that several fields had becomes the new name of each, so it can
    become several names. Other names, and references, are kept. An action
    whose names change gets a new array of targets, so an array shared with
    other objects is not changed. JavaScript is not changed.

    Args:
        writer (PdfWriter): The PDF, whose fields the block renames.

    Yields:
        None: Control returns to the block.
    """
    fields = [(field, get_full_name(field)) for field in get_fields(writer)]
    yield

    # an ordered dict for each old name, whose keys are its new names
    names: Dict[str, Dict[str, None]] = {}
    for field, name in fields:
        names.setdefault(name, {})[get_full_name(field)] = None
    if all(list(new) == [old] for old, new in names.items()):
        return

    for action, key, targets in _find_actions(writer.root_object).targets:
        renamed = []
        for target in targets:
            name = target.get_object()
            # an unknown name stays, as a target that isn't a name does
            new = list(names.get(name, [name])) if isinstance(name, str) else [name]
            renamed.extend(
                [target] if new == [name] else [TextStringObject(each) for each in new]
            )
        if renamed != targets:
            action[NameObject(key)] = (
                ArrayObject(renamed)
                if isinstance(action[key], ArrayObject) or len(renamed) > 1
                else renamed[0]
            )


def get_full_name(obj: DictionaryObject) -> str:
    """
    Gets the fully qualified name of a field or widget from its ancestors.

    Args:
        obj (DictionaryObject): A field or widget annotation.

    Returns:
        str: The partial names (`/T`) along its `/Parent` chain, outermost
            first, joined with dots. The chain ends at a cycle.
    """
    parts = []
    seen = set()
    node: Optional[DictionaryObject] = obj
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        name = get_entry(node, T)
        if isinstance(name, str):
            parts.append(str(name))
        node = get_dictionary(node, Parent)

    return ".".join(reversed(parts))


def _get_action_type(action: DictionaryObject) -> Optional[NameObject]:
    """
    Gets the type of an action.

    Args:
        action (DictionaryObject): A dictionary in an action entry.

    Returns:
        Optional[NameObject]: Its resolved `/S` entry, or None when that is
            missing or not a name, as in some structure attributes.
    """
    kind = get_entry(action, S)
    return kind if isinstance(kind, NameObject) else None


class _FormActions(NamedTuple):
    """
    The actions reachable from a catalog, found before any field is removed.

    Attributes:
        entries (list): The `(dictionary, key)` pairs of the `/A`,
            `/OpenAction`, navigation node `/NA` and `/PA`, and `/AA` trigger
            entries whose value is a dictionary.
        following (dict): Each action with the actions in its `/Next`,
            listed before removal, keyed by its `id`.
        targets (list): An `(action, key, targets)` triple for each ResetForm,
            SubmitForm, and Hide action: the entry that names its targets and
            a list of them. The list is taken before removal, which changes
            arrays such as `/Kids` in place, so an action whose array is
            shared with them still lists every target it had.
        additional (dict): Each `/AA` dictionary with the dictionaries that
            hold it, keyed by its `id`.
    """

    entries: list
    following: dict
    targets: list
    additional: dict


def _find_actions(root: DictionaryObject) -> _FormActions:
    """
    Finds the actions in the objects reachable from a catalog.

    Every dictionary and array reachable from the catalog is visited once. The
    dictionaries in an `/A`, `/OpenAction`, `/NA`, `/PA`, or `/AA` trigger
    entry are actions; `/NA` and `/PA` are the forward and backward actions of
    a navigation node. So are the dictionaries with both an `/S` entry, which
    every action has, and a `/Next` entry, and the dictionaries in that
    `/Next`. Outline items and navigation nodes, whose `/Next` is the next
    item or node, have no `/S`.
    Stream contents are not read.

    Args:
        root (DictionaryObject): The document catalog.

    Returns:
        _FormActions: The entries that hold actions, the actions that follow
            each action, and the targets of the ResetForm, SubmitForm, and
            Hide actions among them.
    """
    entries = []
    chains = []
    additional: Dict[int, tuple[DictionaryObject, list]] = {}
    stack: list = [root]
    seen = set()
    while stack:
        obj = stack.pop().get_object()
        if not isinstance(obj, (ArrayObject, DictionaryObject)) or id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, ArrayObject):
            stack.extend(obj)
            continue

        for key in obj:
            value = obj.raw_get(key)
            target = value.get_object()
            if key == Next and S in obj:
                chains.append(obj)
            elif key in (A, OpenAction, NA, PA) and isinstance(
                target, DictionaryObject
            ):
                entries.append((obj, key))
            elif key == AA and isinstance(target, DictionaryObject):
                if id(target) not in additional:
                    additional[id(target)] = (target, [])
                    entries.extend(
                        (target, trigger)
                        for trigger in target
                        if isinstance(target[trigger], DictionaryObject)
                    )
                additional[id(target)][1].append(obj)
            stack.append(value)

    return _FormActions(entries, *_list_actions(entries, chains), additional)


def _list_actions(entries: list, chains: list) -> tuple[dict, list]:
    """
    Lists the actions that follow each action, and the targets of form actions.

    Args:
        entries (list): The `(dictionary, key)` pairs of the entries that hold
            actions.
        chains (list): The actions with a `/Next` entry.

    Returns:
        tuple[dict, list]: The `following` and `targets` of `_FormActions`,
            for the actions in `entries`, the ones in `chains`, and the ones
            that follow them.
    """
    actions = {id(container[key]): container[key] for container, key in entries}
    for chain in chains:
        actions[id(chain)] = chain
        for each in _get_next(chain):
            action = each.get_object()
            if isinstance(action, DictionaryObject):
                actions[id(action)] = action

    following = {}
    targets = []
    for action in actions.values():
        following[id(action)] = (action, _get_next(action))
        key = NAMED_TARGETS.get(_get_action_type(action))
        if key is not None and key in action:
            value = action[key]
            targets.append(
                (
                    action,
                    key,
                    list(value)
                    if isinstance(value, ArrayObject)
                    else [action.raw_get(key)],
                )
            )

    return following, targets


def _remove_action_targets(
    actions: _FormActions, detached: Dict[int, DictionaryObject], names: set
) -> None:
    """
    Removes removed fields from the form actions that name them.

    ResetForm and SubmitForm actions name fields in `/Fields`, and Hide
    actions name fields and annotations in `/T`, by reference or by fully
    qualified name. Every action found by `_find_actions` is searched. A
    reference to a detached object, or to a descendant of one, is removed,
    and so is a name in `names`. The action gets a new array of its remaining
    targets, so an array shared with other objects, such as a field's
    `/Kids`, is not changed by it.

    An empty `/Fields` makes ResetForm and SubmitForm act on every field, and
    a Hide action without targets has nothing to act on, so an action that
    would be left without targets stops acting instead: it becomes a no-op in
    place, as described in `_make_no_op`. A ResetForm or SubmitForm action
    that acts on every field except the ones it names (`INCLUDE_EXCLUDE`) is
    kept with an empty `/Fields`, which still means every field. No action is
    taken out of a `/Next`, since some viewers, such as PDFium, stop running a
    trigger's actions when they reach one a second time, so every chain keeps
    its shape. An entry that holds actions is deleted when it reaches an
    action that stopped acting and none of the actions it reaches still act,
    counting no-ops left by earlier removals, since running it would do
    nothing, unless it is an `/A` that another entry would act in place of, as
    described in `_delete_entries`. An `/AA` dictionary left without triggers
    is deleted too.

    Args:
        actions (_FormActions): The actions, found before removal.
        detached (Dict[int, DictionaryObject]): Detached fields and widgets
            keyed by `id`.
        names (set): The fully qualified names of the removed fields that no
            remaining field has.
    """
    stopped = {
        id(action)
        for action, key, targets in actions.targets
        if _remove_targets(action, key, targets, detached, names)
    }
    if not stopped:
        return

    for key in stopped:
        _make_no_op(actions.following[key][0])

    live = _get_reaching(
        actions.following,
        {
            key
            for key, (action, _) in actions.following.items()
            if not _is_no_op(action)
        },
    )
    _delete_entries(actions, _get_reaching(actions.following, stopped) - live, live)


def _delete_entries(actions: _FormActions, inert: set, live: set) -> None:
    """
    Deletes the entries whose action is in a set.

    An `/A` entry that would let another entry act instead is kept, as
    described in `_overrides_other_entry`. When an `/AA` `/U` trigger is
    deleted, the `/A` of the same dictionary is deleted too if none of the
    actions it reaches act, so that a no-op kept for that trigger by an
    earlier removal doesn't outlive it. An `/AA` dictionary left without
    triggers is deleted too.

    Args:
        actions (_FormActions): The actions, found before removal.
        inert (set): The `id` of each action whose entries are deleted.
        live (set): The `id` of each action that acts, or from which one
            that acts can be reached through `/Next`.
    """
    deleted = set(inert)
    for triggers, owners in actions.additional.values():
        released = get_entry(triggers, U)
        if released is None or id(released) not in deleted:
            continue
        for owner in owners:
            action = get_entry(owner, A)
            if isinstance(action, DictionaryObject) and id(action) not in live:
                deleted.add(id(action))

    emptied = set()
    for container, key in actions.entries:
        if id(container[key]) in deleted and not _overrides_other_entry(
            container, key, deleted
        ):
            del container[key]
            if not container:
                emptied.add(id(container))

    for actions_dict, owners in actions.additional.values():
        if id(actions_dict) in emptied:
            for owner in owners:
                del owner[AA]


def _overrides_other_entry(container: DictionaryObject, key: str, inert: set) -> bool:
    """
    Checks whether deleting an `/A` entry would let another entry act instead.

    An annotation's `/A` takes precedence over the `/U` trigger of its `/AA`
    (ISO 32000-1, Table 194), so deleting it would let that trigger act on
    mouse release. A link annotation or outline item is not permitted to have
    both `/A` and `/Dest`, so a viewer may read either one when both are
    present.

    Args:
        container (DictionaryObject): The dictionary with the entry.
        key (str): The entry's key.
        inert (set): The `id` of each action whose entries are deleted.

    Returns:
        bool: True if `key` is `/A` and the dictionary has a `/Dest`, or an
            `/AA` whose `/U` action is not deleted too.
    """
    if key != A:
        return False

    if get_entry(container, Dest) is not None:
        return True

    triggers = get_dictionary(container, AA)
    released = get_entry(triggers, U) if triggers is not None else None
    return isinstance(released, DictionaryObject) and id(released) not in inert


def _remove_targets(
    action: DictionaryObject,
    key: str,
    targets: list,
    detached: Dict[int, DictionaryObject],
    names: set,
) -> bool:
    """
    Removes removed fields from the targets of one form action.

    Args:
        action (DictionaryObject): A ResetForm, SubmitForm, or Hide action.
        key (str): The entry that names its targets.
        targets (list): Its targets, listed before removal.
        detached (Dict[int, DictionaryObject]): Detached fields and widgets
            keyed by `id`.
        names (set): The fully qualified names of the removed fields.

    Returns:
        bool: True if the action would be left without targets and must
            stop acting instead, as described in `_remove_action_targets`.
    """
    remaining = [
        each
        for each in targets
        if not _is_removed_target(each.get_object(), detached, names)
    ]
    if len(remaining) == len(targets):
        return False

    flags = get_entry(action, Flags)
    if not remaining and (
        _get_action_type(action) == Hide
        or not (isinstance(flags, int) and flags & INCLUDE_EXCLUDE)
    ):
        return True

    action[NameObject(key)] = ArrayObject(remaining)
    return False


def _is_removed_target(
    target: object, detached: Dict[int, DictionaryObject], names: set
) -> bool:
    """
    Checks whether a form action's target is a removed field.

    Args:
        target (object): A resolved target, such as a field or a name.
        detached (Dict[int, DictionaryObject]): Detached fields and widgets
            keyed by `id`.
        names (set): The fully qualified names of the removed fields.

    Returns:
        bool: True if `target` names a removed field, or is a detached object
            or a descendant of one.
    """
    if isinstance(target, str):
        return str(target) in names

    return _is_detached(target, detached)


def _get_next(action: DictionaryObject) -> list:
    """
    Gets the actions that follow an action.

    Args:
        action (DictionaryObject): An action dictionary.

    Returns:
        list: The entries of its `/Next` array, its single `/Next` action, or
            an empty list without `/Next`.
    """
    if Next not in action:
        return []

    following = action[Next]
    return (
        list(following)
        if isinstance(following, ArrayObject)
        else [action.raw_get(Next)]
    )


def _get_reaching(following: dict, keys: set) -> set:
    """
    Finds the actions from which an action in a set can be reached.

    The `/Next` links are followed backwards from the actions in the set, so
    each action is visited once, including in shared branches and cycles.

    Args:
        following (dict): Each action with the actions in its `/Next`, keyed
            by its `id`, as `_FormActions` lists them.
        keys (set): The `id` of each action to reach.

    Returns:
        set: The `id` of each action in `keys`, and of each action from which
            one of them can be reached through `/Next`.
    """
    preceding: Dict[int, list] = {}
    for key, (_, next_actions) in following.items():
        for each in next_actions:
            preceding.setdefault(id(each.get_object()), []).append(key)

    result = set(keys)
    stack = list(keys)
    while stack:
        for key in preceding.get(stack.pop(), []):
            if key not in result:
                result.add(key)
                stack.append(key)

    return result


def _make_no_op(action: DictionaryObject) -> None:
    """
    Makes an action do nothing, keeping its `/Type` and `/Next`.

    The action becomes a Hide action with an empty `/T`, which hides no
    annotation. Hide and `/Next` are both PDF 1.2, so this suits any PDF with
    an action chain. Its other entries, which belonged to its old type, are
    removed.

    Args:
        action (DictionaryObject): The action, changed in place.
    """
    for key in list(action):
        if key not in (Type, Next):
            del action[key]
    action[NameObject(S)] = NameObject(Hide)
    action[NameObject(T)] = ArrayObject()


def _is_no_op(action: DictionaryObject) -> bool:
    """
    Checks whether an action is a no-op that `_make_no_op` could have made.

    Args:
        action (DictionaryObject): A dictionary in an action entry.

    Returns:
        bool: True if it is a Hide action whose `/T` is an empty array.
    """
    targets = get_entry(action, T)
    return (
        _get_action_type(action) == Hide
        and isinstance(targets, ArrayObject)
        and not targets
    )


def detach_field(writer: PdfWriter, field: DictionaryObject) -> List[DictionaryObject]:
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
        List[DictionaryObject]: The detached objects: `field` followed by each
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

    writer = PdfWriter(BytesIO(pdf))
    share_inline_objects(writer)
    with BytesIO() as f:
        writer.write(f)
        result = f.getvalue()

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
        obj = cast(DictionaryObject, get_dictionary(obj, Parent))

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
    A reused entry is updated with `_merge_inline`, so references to it, such
    as `/CO` entries or actions, now refer to the object on the page. An
    entry is reused only when it is the one exact copy among the matching
    entries, or the only matching entry. Otherwise the inline object becomes
    a new indirect object, added to its container.

    Copies are looked up in an index of each container, as `_CopyFinder`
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
    finder = _CopyFinder(writer)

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
                    cast(IndirectObject, page.indirect_reference),
                    finder,
                )
                finder.replace(annots, index, annot)
            _share_inline_parents(writer, annot, finder)


def _share_inline_widget(
    writer: PdfWriter,
    widget: DictionaryObject,
    page: IndirectObject,
    finder: "_CopyFinder",
) -> IndirectObject:
    """
    Returns the reference that replaces an inline page widget.

    Args:
        writer (PdfWriter): The PDF writer that owns the page and field tree.
        widget (DictionaryObject): The inline widget annotation.
        page (IndirectObject): The page whose `/Annots` lists the widget.
        finder (_CopyFinder): Finds the widget's copy, and records that the
            returned reference is used for a page widget.

    Returns:
        IndirectObject: The reused copy, or a new indirect object.
    """
    container, copy = finder.find_widget_copy(widget, page)
    reference = (
        copy if copy is not None else writer._add_object(widget)  # type: ignore[attr-defined] # noqa: SLF001 # pylint: disable=W0212
    )
    finder.claim(reference)
    if copy is None:
        finder.append(container, reference)
    else:
        _merge_inline(
            cast(DictionaryObject, copy.get_object()),
            widget,
            () if widget.get(P) == page else (P,),
        )

    return reference


def _share_inline_parents(
    writer: PdfWriter, child: IndirectObject, finder: "_CopyFinder"
) -> None:
    """
    Replaces inline fields along the `/Parent` chain of an indirect object.

    Args:
        writer (PdfWriter): The PDF writer that owns the field tree.
        child (IndirectObject): A page widget, referenced indirectly.
        finder (_CopyFinder): Finds the copies of the inline fields.
    """
    obj = cast(DictionaryObject, child.get_object())
    seen = set()
    while (parent := get_dictionary(obj, Parent)) is not None and id(obj) not in seen:
        seen.add(id(obj))
        reference = obj.raw_get(Parent)
        if not isinstance(reference, IndirectObject):
            reference = _share_inline_parent(writer, parent, child, finder)
            obj[NameObject(Parent)] = reference
            finder.changed(obj, child)
        child = reference
        obj = cast(DictionaryObject, reference.get_object())


def _share_inline_parent(
    writer: PdfWriter,
    parent: DictionaryObject,
    child: IndirectObject,
    finder: "_CopyFinder",
) -> IndirectObject:
    """
    Returns the reference that replaces an inline parent field.

    Args:
        writer (PdfWriter): The PDF writer that owns the field tree.
        parent (DictionaryObject): The inline parent field.
        child (IndirectObject): The child whose `/Parent` it is.
        finder (_CopyFinder): Finds the parent's copy.

    Returns:
        IndirectObject: The reused copy, or a new indirect object.
    """
    container, copy = finder.find_parent_copy(parent, child)
    if copy is None:
        reference = writer._add_object(parent)  # type: ignore[attr-defined] # noqa: SLF001 # pylint: disable=W0212
        finder.append(container, reference)
        return reference

    finder.merge(copy, parent)
    return copy


def _merge_inline(
    copy: DictionaryObject, obj: DictionaryObject, skip: tuple = ()
) -> None:
    """
    Updates a reused copy with the entries of the inline object it replaces.

    The inline object's values win, and the copy keeps the entries the inline
    object lacks, such as actions added to the field. When both have an
    additional-actions (`/AA`) dictionary, the copy gets a new one with the
    triggers of both, taking the inline object's action for a trigger both
    have. Null entries are treated as absent, as ISO 32000-1 specifies, so
    they don't replace the copy's entries or triggers.

    Args:
        copy (DictionaryObject): The reused entry, updated in place.
        obj (DictionaryObject): The inline object.
        skip (tuple): Keys of `obj` not copied, such as a parent's `/Kids`.
    """
    actions = get_dictionary(copy, AA)
    inline_actions = get_dictionary(obj, AA)
    copy.update(
        {key: value for key, value in _get_entries(obj).items() if key not in skip}
    )
    if actions is not None and inline_actions is not None:
        copy[NameObject(AA)] = DictionaryObject(
            _get_entries(actions) | _get_entries(inline_actions)
        )


def _get_entries(obj: DictionaryObject) -> dict:
    """
    Gets the entries of a dictionary that are not null.

    Args:
        obj (DictionaryObject): The dictionary.

    Returns:
        dict: Its keys and raw values, without entries whose value is null.
    """
    return {
        key: obj.raw_get(key)
        for key in obj
        if not isinstance(obj.raw_get(key).get_object(), NullObject)
    }


# the limit on the values that finding the copies of inline objects reads,
# as share_inline_objects describes: a floor, and this much more for each
# inline object and each entry of each container searched
_MATCHING_WORK_FLOOR = 100_000
_MATCHING_WORK_PER_OBJECT = 64
# a string or a key counts once more toward the limit for every this many
# characters
_CHARACTERS_PER_VALUE = 64
# the bucket of entries whose /T isn't indexed, as _title_key describes
_UNINDEXED = object()
# a value that _value_key doesn't tell apart from other such values
_OTHER_VALUE = ("other",)
_UNSET = object()
_END = object()


class _MatchingLimitError(Exception):
    """
    Raised when finding copies has counted more values than the limit allows.
    """


class _Bucket:
    """
    Entries of a container that share a key, each counted as often as the
    container lists it.

    The members map each object number to its count and to the first
    reference to it, since a reference with that number is the same object.
    `singles` counts the members that the container lists once, since only
    such a member can be the one entry equal to an inline object.
    """

    def __init__(self) -> None:
        """
        Creates an empty bucket.
        """
        super().__init__()
        self.members: Dict[int, list] = {}
        self.total = 0
        self.singles = 0

    def add(self, reference: IndirectObject, count: int = 1) -> None:
        """
        Adds an entry, or counts it again.

        Args:
            reference (IndirectObject): The entry.
            count (int): How often the container lists it. Defaults to 1.
        """
        member = self.members.get(reference.idnum)
        if member is None:
            self.members[reference.idnum] = [count, reference]
            self.singles += count == 1
        else:
            self.singles -= member[0] == 1
            member[0] += count
        self.total += count

    def discard(self, idnum: int) -> None:
        """
        Removes the entries with an object number, if there are any.

        Args:
            idnum (int): The object number.
        """
        member = self.members.pop(idnum, None)
        if member is not None:
            self.total -= member[0]
            self.singles -= member[0] == 1


class _WidgetCopies:
    """
    The possible copies of page widgets among a container's entries with
    one `/T`.

    These are the widget annotations that are on no page and not used for a
    page widget yet, which `eligible` holds. `groups` maps `(rect, page)` to
    those whose `/Rect` is `rect` and whose `/P` is the page `page`, and
    `(rect, None)` to those without `/P`, as the tiers of
    `share_inline_objects` need. `contents` maps such a pair to the entries
    of its group by the key that `_CopyFinder._content` gives, so that an
    inline object is compared only with those that can be equal to it. A
    group's entries get their keys only once a lookup finds more than one in
    it, and one of them that its container lists once, since only then is a
    copy picked by its content.
    """

    def __init__(self, generation: int) -> None:
        """
        Creates empty groups.

        Args:
            generation (int): The `_CopyFinder` generation they are built
                in. When it changes, they are built again.
        """
        super().__init__()
        self.generation = generation
        self.eligible = _Bucket()
        self.groups: Dict[tuple, _Bucket] = {}
        self.contents: Dict[tuple, Dict[frozenset, _Bucket]] = {}


class _ContainerIndex:
    """
    The indirect dictionary entries of a `/Kids` or `/Fields` array, by `/T`.

    Only such entries can be copies. The index is built once and kept up to
    date as `_CopyFinder` adds entries to the array. A `/T` never changes
    while copies are shared, since an entry is merged only with an inline
    object whose `/T` equals its own.
    """

    def __init__(self, container: ArrayObject) -> None:
        """
        Indexes the entries of an array.

        Args:
            container (ArrayObject): The array, which the index keeps, so
                that its `id` stays its own.
        """
        super().__init__()
        self.container = container
        self.titles: Dict[object, _Bucket] = {}
        self.others = _Bucket()
        self.widgets: Dict[object, _WidgetCopies] = {}
        for entry in container:
            self.add(entry)

    def add(self, entry: object) -> None:
        """
        Adds an entry of the array, if it is an indirect dictionary.

        Args:
            entry (object): The entry.
        """
        if not isinstance(entry, IndirectObject):
            return
        obj = entry.get_object()
        if not isinstance(obj, DictionaryObject):
            return
        key = _title_key(obj.get(T))
        if key is _UNINDEXED:
            self.others.add(entry)
            return
        bucket = self.titles.get(key)
        if bucket is None:
            bucket = self.titles[key] = _Bucket()
        bucket.add(entry)


class _CopyFinder:
    """
    Finds the copies that `share_inline_objects` reuses, using indexes.

    It finds the same entries as comparing the inline object with every
    entry of its container would, as the docstring of `share_inline_objects`
    describes. Each container is indexed by `/T` once, as `_ContainerIndex`
    describes, and the possible copies of page widgets are grouped further,
    as `_WidgetCopies` describes. A container lists the same entry any
    number of times, and an entry is counted that many times instead of
    being compared again. The entries a page widget uses are removed from
    the groups, and the `/Kids` arrays of parents are read once into sets.

    The groups change only when an entry that can be a page widget's copy
    changes. This happens only in malformed field trees, where a parent field
    is also a widget annotation. Then every group is built again before it is
    used, and the groups it replaces are released.

    Building the groups and looking up copies count the values they read
    toward the limit that `share_inline_objects` describes: each entry they
    go through, each number of a `/Rect`, each entry of a dictionary that
    `_content` gives a key for, and the values that comparing two objects
    can go through, as `_size` counts them. Values are counted before they
    are read, and a walk that counts them stops once they pass what is left
    of the limit, so no lookup goes much past it. Indexing a container and
    reading a `/Kids` array into a set aren't counted, since each array is
    read once. Indexing a container adds 64 for each of its entries to the
    limit, so that the first lookup in a large container can group its
    entries. Grouping them again after a change adds nothing.
    """

    def __init__(self, writer: PdfWriter) -> None:
        """
        Prepares to find copies in a PDF.

        Args:
            writer (PdfWriter): The PDF writer whose inline objects are
                shared.
        """
        super().__init__()
        acroform = get_dictionary(writer.root_object, AcroForm)
        self._root_fields = (
            get_array(acroform, Fields) if acroform is not None else ArrayObject()
        )
        self._on_pages = {
            id(annot.get_object())
            for page in writer.pages
            for annot in get_array(page, Annots)
        }
        self._claimed = set()
        # object number -> id of each group that holds the entry -> the group
        self._where: Dict[int, Dict[int, _Bucket]] = {}
        self._indexes: Dict[int, _ContainerIndex] = {}
        self._kids: Dict[int, tuple[ArrayObject, set]] = {}
        self._generation = 0
        self._objects = 0
        self._allowance = 0
        self._work = 0
        self._stopped = False

    def find_widget_copy(
        self, widget: DictionaryObject, page: IndirectObject
    ) -> tuple[ArrayObject, Optional[IndirectObject]]:
        """
        Finds the copy of an inline page widget.

        Args:
            widget (DictionaryObject): The inline widget annotation.
            page (IndirectObject): The page whose `/Annots` lists the widget.

        Returns:
            tuple[ArrayObject, Optional[IndirectObject]]: The container
                searched, which is the widget's parent `/Kids` or the
                AcroForm `/Fields` array, and the copy, or None when the
                match is not unique or the lookups reached their limit.
        """
        parent = get_dictionary(widget, Parent)
        container = get_array(parent, Kids) if parent is not None else self._root_fields
        return container, self._run(
            lambda: self._find_widget_copy(container, widget, page)
        )

    def find_parent_copy(
        self, parent: DictionaryObject, child: IndirectObject
    ) -> tuple[ArrayObject, Optional[IndirectObject]]:
        """
        Finds the copy of an inline parent field.

        Args:
            parent (DictionaryObject): The inline parent field.
            child (IndirectObject): The child whose `/Parent` it is.

        Returns:
            tuple[ArrayObject, Optional[IndirectObject]]: The container
                searched, which is the parent's own parent `/Kids` or the
                AcroForm `/Fields` array, and the copy, or None when the
                match is not unique or the lookups reached their limit.
        """
        grandparent = get_dictionary(parent, Parent)
        container = (
            get_array(grandparent, Kids)
            if grandparent is not None
            else self._root_fields
        )
        return container, self._run(
            lambda: self._find_parent_copy(container, parent, child)
        )

    def claim(self, reference: IndirectObject) -> None:
        """
        Records that an entry is used for a page widget.

        Args:
            reference (IndirectObject): The reused copy or the new object.
        """
        self._claimed.add(reference.idnum)
        for bucket in self._where.pop(reference.idnum, {}).values():
            bucket.discard(reference.idnum)

    def append(self, container: ArrayObject, reference: IndirectObject) -> None:
        """
        Adds a new object to a container.

        Args:
            container (ArrayObject): The container.
            reference (IndirectObject): The new object.
        """
        container.append(reference)
        self._added(container, reference)

    def replace(
        self, array: ArrayObject, index: int, reference: IndirectObject
    ) -> None:
        """
        Replaces an inline entry of an array, such as a page's `/Annots`.

        Args:
            array (ArrayObject): The array, which can also be a container.
            index (int): The position of the inline entry.
            reference (IndirectObject): The entry that replaces it.
        """
        array[index] = reference
        self._added(array, reference)

    def merge(self, copy: IndirectObject, parent: DictionaryObject) -> None:
        """
        Updates a reused copy of a parent field with the inline parent.

        When the copy can be a page widget's copy before or after, the groups
        are built again before they are used.

        Args:
            copy (IndirectObject): The reused copy.
            parent (DictionaryObject): The inline parent, whose `/Kids` the
                copy doesn't take, as `_merge_inline` describes.
        """
        obj = cast(DictionaryObject, copy.get_object())
        could_be_copy = self._may_be_copy(obj, copy)
        _merge_inline(obj, parent, (Kids,))
        if could_be_copy or self._may_be_copy(obj, copy):
            self._generation += 1

    def changed(self, obj: DictionaryObject, reference: IndirectObject) -> None:
        """
        Records that an object changed, such as its `/Parent`.

        Args:
            obj (DictionaryObject): The object.
            reference (IndirectObject): Its reference.
        """
        if self._may_be_copy(obj, reference):
            self._generation += 1

    def _may_be_copy(self, obj: object, reference: IndirectObject) -> bool:
        """
        Checks whether an object can be the copy of a page widget.

        Args:
            obj (object): The resolved object.
            reference (IndirectObject): Its reference.

        Returns:
            bool: True if it is a widget annotation on no page that isn't
                used for a page widget yet.
        """
        return (
            is_widget_annotation(obj)
            and id(obj) not in self._on_pages
            and reference.idnum not in self._claimed
        )

    def _added(self, array: ArrayObject, reference: IndirectObject) -> None:
        """
        Keeps the index and `/Kids` set of an array up to date.

        Args:
            array (ArrayObject): The array that now lists `reference`.
            reference (IndirectObject): The added entry.
        """
        index = self._indexes.get(id(array))
        if index is not None:
            index.add(reference)
        kids = self._kids.get(id(array))
        if kids is not None:
            kids[1].add(_reference_key(reference))
        self.changed(cast(DictionaryObject, reference.get_object()), reference)

    def _run(
        self, find: Callable[[], Optional[IndirectObject]]
    ) -> Optional[IndirectObject]:
        """
        Runs a lookup for one inline object, unless the limit was reached.

        Args:
            find (Callable[[], Optional[IndirectObject]]): The lookup.

        Returns:
            Optional[IndirectObject]: The copy it finds, or None when the
                lookups reached their limit.
        """
        self._objects += 1
        if self._stopped:
            return None
        try:
            return find()
        except _MatchingLimitError:
            self._stopped = True
            return None

    def _spend(self, values: int = 1) -> None:
        """
        Counts values toward the limit, before they are read.

        Args:
            values (int): How many values. Defaults to 1.

        Raises:
            _MatchingLimitError: When the limit is exceeded.
        """
        self._work += values
        if self._remaining() < 0:
            raise _MatchingLimitError

    def _remaining(self) -> int:
        """
        Gets how many more values the lookups may count.

        Returns:
            int: The limit, less the values counted so far.
        """
        return (
            _MATCHING_WORK_FLOOR
            + _MATCHING_WORK_PER_OBJECT * self._objects
            + self._allowance
            - self._work
        )

    def _equal(self, value: object, other: object, sizes: Dict[int, int]) -> bool:
        """
        Compares two values, counting what the comparison can go through.

        `other` is counted, as `_size` counts it, the first time a lookup
        compares it, so a lookup that compares nothing doesn't count it. The
        comparison goes through at most as many values as the smaller of the
        two has, so `value` is counted only up to the size of `other`, once
        for counting it and once for the comparison.

        Args:
            value (object): A raw value of an entry.
            other (object): A raw value of the inline object.
            sizes (Dict[int, int]): The sizes of the values of the inline
                object that the lookup counted, by `id`, which this adds to.

        Returns:
            bool: Whether `value == other`.

        Raises:
            _MatchingLimitError: When counting `other`, or the comparison,
                could go past the limit, before either goes through it.
        """
        other_size = sizes.get(id(other))
        if other_size is None:
            other_size = sizes[id(other)] = _size(other, self._remaining())
            self._spend(other_size)
        cap = min(other_size, self._remaining() // 2)
        self._spend(2 * _size(value, cap))
        return value == other

    def _rect(
        self, annot: DictionaryObject, cache: Optional[Dict[int, list]] = None
    ) -> list:
        """
        Gets the `/Rect` of an annotation, counting each number as it is read.

        Args:
            annot (DictionaryObject): The annotation.
            cache (Optional[Dict[int, list]]): The rectangles that a lookup
                read, by `id`, which this reads from and adds to, or None to
                read it again. Defaults to None.

        Returns:
            list: The rectangle, as `_get_rect` gives it.

        Raises:
            _MatchingLimitError: When its numbers go past the limit.
        """
        if cache is not None and id(annot) in cache:
            return cache[id(annot)]
        self._spend()
        for each in get_array(annot, Rect):
            self._spend(_size(each.get_object(), self._remaining()))
        rect = _get_rect(annot)
        if cache is not None:
            cache[id(annot)] = rect
        return rect

    def _content(self, obj: DictionaryObject) -> frozenset:
        """
        Gets a key that is the same for dictionaries that are equal.

        Dictionaries with different keys are not equal, and `_WidgetCopies`
        compares an inline widget only with the entries whose key is the
        same, since others can't be equal to it. Each entry is counted as it
        is read, with its key and a string value, which are hashed.

        Args:
            obj (DictionaryObject): The dictionary.

        Returns:
            frozenset: Each key of `obj` with its value, as `_value_key`
                gives it.

        Raises:
            _MatchingLimitError: When its entries go past the limit.
        """
        self._spend()
        items = []
        for key, value in obj.items():
            self._spend(1 + _characters(key) + _characters(value))
            items.append((key, _value_key(value)))
        return frozenset(items)

    def _index(self, container: ArrayObject) -> _ContainerIndex:
        """
        Gets the index of a container, building it the first time.

        Building it adds `_MATCHING_WORK_PER_OBJECT` for each entry to the
        limit, so that the first lookup can group the entries.

        Args:
            container (ArrayObject): The container.

        Returns:
            _ContainerIndex: Its index.
        """
        index = self._indexes.get(id(container))
        if index is None:
            index = _ContainerIndex(container)
            self._indexes[id(container)] = index
            self._allowance += _MATCHING_WORK_PER_OBJECT * len(container)
        return index

    def _kid_keys(self, kids: ArrayObject) -> set:
        """
        Gets the references a `/Kids` array lists, reading it the first time.

        An empty array isn't kept, since `get_array` gives a new one for a
        missing `/Kids`, and it is read again the next time.

        Args:
            kids (ArrayObject): The array, which is kept, so that its `id`
                stays its own.

        Returns:
            set: The `_reference_key` of each indirect entry.
        """
        if not kids:
            return set()
        cached = self._kids.get(id(kids))
        if cached is None:
            cached = (
                kids,
                {
                    _reference_key(kid)
                    for kid in kids
                    if isinstance(kid, IndirectObject)
                },
            )
            self._kids[id(kids)] = cached
        return cached[1]

    def _find_widget_copy(
        self, container: ArrayObject, widget: DictionaryObject, page: IndirectObject
    ) -> Optional[IndirectObject]:
        """
        Finds the copy of an inline page widget in a container.

        Args:
            container (ArrayObject): The container.
            widget (DictionaryObject): The inline widget annotation.
            page (IndirectObject): The page whose `/Annots` lists the widget.

        Returns:
            Optional[IndirectObject]: The copy, or None when the match is not
                unique.
        """
        index = self._index(container)
        key = _title_key(widget.get(T))
        if key is _UNINDEXED:
            return self._find_unindexed_widget_copy(index.others, widget, page)

        copies, rect = self._get_widget_copies(index, key, widget)
        if not copies.eligible.total:
            return None
        if rect is _UNSET:
            rect = _rect_key(self._rect(widget))
        for tier in (page, None):
            group = copies.groups.get((rect, tier))
            if group is not None and group.total:
                return self._pick_from_group(copies, (rect, tier), group, widget)

        return None

    def _pick_from_group(
        self,
        copies: _WidgetCopies,
        key: tuple,
        group: _Bucket,
        widget: DictionaryObject,
    ) -> Optional[IndirectObject]:
        """
        Picks the copy of an inline page widget among the entries of a group.

        The entries are compared by content only when one of them can be the
        only entry equal to the widget: a container lists it once, and its
        content key is the widget's.

        Args:
            copies (_WidgetCopies): The groups the group belongs to.
            key (tuple): The group's `(rect, page)` pair.
            group (_Bucket): The group, which isn't empty.
            widget (DictionaryObject): The inline widget annotation.

        Returns:
            Optional[IndirectObject]: The only entry, or else the only one
                equal to the widget, or None.
        """
        if group.total == 1:
            return next(iter(group.members.values()))[1]
        if not group.singles:
            return None
        exact = self._get_contents(copies, key, group).get(self._content(widget))
        if exact is None or not exact.singles:
            return None
        return self._pick_exact(exact.members.values(), widget)

    def _get_contents(
        self, copies: _WidgetCopies, key: tuple, group: _Bucket
    ) -> Dict[frozenset, _Bucket]:
        """
        Gets the entries of a group by their content, the first time it is
        needed.

        Args:
            copies (_WidgetCopies): The groups the group belongs to.
            key (tuple): The group's `(rect, page)` pair.
            group (_Bucket): The group, which has more than one entry.

        Returns:
            Dict[frozenset, _Bucket]: The entries by the key that `_content`
                gives.
        """
        contents = copies.contents.get(key)
        if contents is None:
            contents = {}
            for idnum, (count, reference) in group.members.items():
                content = self._content(cast(DictionaryObject, reference.get_object()))
                bucket = contents.get(content)
                if bucket is None:
                    bucket = contents[content] = _Bucket()
                self._register(bucket, idnum, reference, count)
            copies.contents[key] = contents
        return contents

    def _get_widget_copies(
        self, index: _ContainerIndex, key: object, widget: DictionaryObject
    ) -> tuple[_WidgetCopies, object]:
        """
        Gets the possible copies of page widgets with one `/T`.

        They are grouped the first time, and again after an entry that can
        be a copy changed, releasing the groups they replace. Each `/Rect` is
        read in the container's order, and the widget's after the first one,
        as comparing the widget with each entry would.

        Args:
            index (_ContainerIndex): The container's index.
            key (object): The `/T`, as `_title_key` gives it.
            widget (DictionaryObject): The inline widget annotation.

        Returns:
            tuple[_WidgetCopies, object]: The groups, and the widget's
                `/Rect` as `_rect_key` gives it, or `_UNSET` when it wasn't
                read.
        """
        copies = index.widgets.get(key)
        if copies is not None and copies.generation == self._generation:
            return copies, _UNSET

        if copies is not None:
            self._release(copies)
        copies = _WidgetCopies(self._generation)
        rect = _UNSET
        bucket = index.titles.get(key)
        for idnum, (count, reference) in bucket.members.items() if bucket else ():
            self._spend()
            obj = cast(DictionaryObject, reference.get_object())
            if not self._may_be_copy(obj, reference):
                continue
            copy_rect = _rect_key(self._rect(obj))
            if rect is _UNSET:
                rect = _rect_key(self._rect(widget))
            self._register(copies.eligible, idnum, reference, count)
            if copy_rect is None:
                continue
            tiers = []
            if isinstance(obj.get(P), IndirectObject):
                tiers.append(obj.get(P))
            if get_dictionary(obj, P) is None:
                tiers.append(None)
            for tier in tiers:
                group = copies.groups.get((copy_rect, tier))
                if group is None:
                    group = copies.groups[(copy_rect, tier)] = _Bucket()
                self._register(group, idnum, reference, count)

        index.widgets[key] = copies
        return copies, rect

    def _register(
        self, bucket: _Bucket, idnum: int, reference: IndirectObject, count: int
    ) -> None:
        """
        Adds an entry to a group, so that `claim` can remove it.

        Args:
            bucket (_Bucket): The group.
            idnum (int): The entry's object number.
            reference (IndirectObject): The entry.
            count (int): How often the container lists it.
        """
        bucket.add(reference, count)
        self._where.setdefault(idnum, {})[id(bucket)] = bucket

    def _release(self, copies: _WidgetCopies) -> None:
        """
        Removes the groups that are built again from what `claim` updates.

        This goes through each entry once more than building them did, so
        it isn't counted again.

        Args:
            copies (_WidgetCopies): The groups that are replaced.
        """
        buckets = [copies.eligible, *copies.groups.values()]
        for contents in copies.contents.values():
            buckets += contents.values()
        for bucket in buckets:
            for idnum in bucket.members:
                self._where.get(idnum, {}).pop(id(bucket), None)

    def _find_unindexed_widget_copy(
        self, bucket: _Bucket, widget: DictionaryObject, page: IndirectObject
    ) -> Optional[IndirectObject]:
        """
        Finds the copy of an inline page widget whose `/T` isn't indexed.

        The widget is compared with every entry whose `/T` isn't indexed
        either, since only those can have an equal `/T`.

        Args:
            bucket (_Bucket): The entries whose `/T` isn't indexed.
            widget (DictionaryObject): The inline widget annotation.
            page (IndirectObject): The page whose `/Annots` lists the widget.

        Returns:
            Optional[IndirectObject]: The copy, or None when the match is not
                unique.
        """
        tiers: List[Callable[[DictionaryObject], bool]] = [
            lambda copy: copy.get(P) == page,
            lambda copy: get_dictionary(copy, P) is None,
        ]
        sizes: Dict[int, int] = {}
        rects: Dict[int, list] = {}
        for matches in tiers:
            found = []
            for count, reference in bucket.members.values():
                self._spend()
                copy = cast(DictionaryObject, reference.get_object())
                if (
                    self._may_be_copy(copy, reference)
                    and self._equal(copy.get(T), widget.get(T), sizes)
                    and self._rect(copy) == self._rect(widget, rects)
                    and matches(copy)
                ):
                    found.append((count, reference))
            if found:
                return self._pick(found, widget)

        return None

    def _find_parent_copy(
        self, container: ArrayObject, parent: DictionaryObject, child: IndirectObject
    ) -> Optional[IndirectObject]:
        """
        Finds the copy of an inline parent field in a container.

        Args:
            container (ArrayObject): The container.
            parent (DictionaryObject): The inline parent field.
            child (IndirectObject): The child whose `/Parent` it is.

        Returns:
            Optional[IndirectObject]: The copy, or None when the match is not
                unique.
        """
        index = self._index(container)
        key = _title_key(parent.get(T))
        bucket = index.others if key is _UNINDEXED else index.titles.get(key)
        if bucket is None:
            return None

        child_key = _reference_key(child)
        sizes: Dict[int, int] = {}
        found = []
        for count, reference in bucket.members.values():
            self._spend()
            copy = cast(DictionaryObject, reference.get_object())
            if (
                key is not _UNINDEXED or self._equal(copy.get(T), parent.get(T), sizes)
            ) and child_key in self._kid_keys(get_array(copy, Kids)):
                found.append((count, reference))

        return self._pick(found, parent) if found else None

    def _pick(
        self, found: List[tuple], obj: DictionaryObject
    ) -> Optional[IndirectObject]:
        """
        Picks the copy among the matching entries.

        Args:
            found (List[tuple]): The count and reference of each matching
                entry.
            obj (DictionaryObject): The inline object.

        Returns:
            Optional[IndirectObject]: The only matching entry, or else the
                only one equal to `obj`, or None. No entry is compared when
                each is listed more than once, since then none can be the
                only one equal to it.
        """
        if sum(count for count, _ in found) == 1:
            return found[0][1]
        if all(count > 1 for count, _ in found):
            return None
        return self._pick_exact(found, obj)

    def _pick_exact(
        self, members: Iterable, obj: DictionaryObject
    ) -> Optional[IndirectObject]:
        """
        Picks the entry equal to an inline object, if it is the only one.

        It stops comparing once a second entry is equal, since then none is
        picked.

        Args:
            members (Iterable): The count and reference of each entry that
                can be equal to `obj`.
            obj (DictionaryObject): The inline object.

        Returns:
            Optional[IndirectObject]: The entry, or None when no entry, or
                more than one, is equal to `obj`.
        """
        sizes: Dict[int, int] = {}
        total = 0
        result = None
        for count, reference in members:
            if self._equal(reference.get_object(), obj, sizes):
                total += count
                if total > 1:
                    return None
                result = reference

        return result


def _title_key(title: object) -> object:
    """
    Gets the key that `_ContainerIndex` indexes a `/T` by.

    A text or byte string, a null, and a missing `/T` are keys themselves,
    since their hashes agree with their equality and are randomized for
    strings. Other values, which a valid field doesn't have, aren't indexed:
    an array can't be hashed, and numbers can be chosen to have the same
    hash, which would make the index slow.

    Args:
        title (object): The raw `/T`, or None when it is missing.

    Returns:
        object: The key, or `_UNINDEXED`.
    """
    if title is None or isinstance(title, (str, bytes, NullObject)):
        return title
    return _UNINDEXED


def _size(value: object, cap: int) -> int:
    """
    Counts the values of a direct object, stopping once there are too many.

    The object is one value, and so is each entry of a dictionary and each
    element of an array in it. A string or byte string, and the key of an
    entry, count once more for every `_CHARACTERS_PER_VALUE` characters. A
    reference is one value, since comparing it doesn't resolve it. Comparing
    two objects goes through at most as many values as the smaller of them
    has. The time this takes grows with the number it returns.

    Args:
        value (object): The raw value.
        cap (int): The count after which it stops.

    Returns:
        int: The number of values, or a number above `cap` when there are
            more than `cap`.
    """
    size = 0
    stack = [iter(((None, value),))]
    while stack and size <= cap:
        item = next(stack[-1], _END)
        if item is _END:
            stack.pop()
            continue
        key, each = item
        size += 1 + _characters(key) + _characters(each)
        if isinstance(each, dict):
            stack.append(iter(dict.items(each)))
        elif isinstance(each, list):
            stack.append(zip(repeat(None), each))

    return size


def _characters(value: object) -> int:
    """
    Counts the values that the characters of a string add.

    Args:
        value (object): The value.

    Returns:
        int: One for every `_CHARACTERS_PER_VALUE` characters of a string or
            byte string, or 0 for any other value.
    """
    if isinstance(value, (str, bytes)):
        return len(value) // _CHARACTERS_PER_VALUE
    return 0


def _rect_key(rect: List[float]) -> Optional[bytes]:
    """
    Gets the key that `_WidgetCopies` groups a `/Rect` by.

    Two rectangles get the same key exactly when they are equal, with `-0.0`
    equal to `0.0`. Their numbers are packed into bytes, whose hashes,
    unlike those of numbers, are randomized.

    Args:
        rect (List[float]): The rectangle, as `_get_rect` gives it.

    Returns:
        Optional[bytes]: The key, or None when a number is not a number,
            since such a rectangle is equal to none.
    """
    if any(math.isnan(each) for each in rect):
        return None
    return struct.pack(f"<{len(rect)}d", *(each + 0.0 for each in rect))


def _value_key(value: object) -> object:
    """
    Gets a key that is the same for values that are equal.

    Strings, references, and nulls are keys themselves. A number is packed
    into bytes as a float, so that an integer and a float that are equal get
    the same key, and their hashes are randomized. An integer too large for a
    float gets the key of the largest float. A boolean is a number too, since
    a PDF boolean is equal to Python's, which is equal to `0` or `1`. Every
    other value, such as an array, gets `_OTHER_VALUE`.

    Args:
        value (object): The raw value.

    Returns:
        object: The key.
    """
    if isinstance(value, (str, bytes, IndirectObject, NullObject)):
        return value
    if isinstance(value, BooleanObject):
        value = bool(value.value)
    if isinstance(value, (int, float)):
        number = min(max(value, -sys.float_info.max), sys.float_info.max)
        return ("number", struct.pack("<d", float(number) + 0.0))
    return _OTHER_VALUE


def _reference_key(reference: IndirectObject) -> tuple:
    """
    Gets a key that is the same for references that are equal.

    Args:
        reference (IndirectObject): The reference.

    Returns:
        tuple: Its object number, generation, and the `id` of its PDF, which
            `IndirectObject.__eq__` compares.
    """
    return reference.idnum, reference.generation, id(reference.pdf)


def _get_rect(annot: DictionaryObject) -> list:
    """
    Gets the `/Rect` of an annotation as numbers.

    Args:
        annot (DictionaryObject): The annotation.

    Returns:
        list: The rectangle's coordinates, or an empty list without one.
    """
    return [float(each.get_object()) for each in get_array(annot, Rect)]
