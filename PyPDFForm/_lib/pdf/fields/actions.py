"""
Keep the form actions that name fields in sync with the field tree.

While fields are renamed, the ResetForm, SubmitForm and Hide actions that name
them are renamed too. When fields are removed, these actions stop naming them,
and an action left without a target is removed with the actions chained to it.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject

from ...backends.pypdf.adapter import get_dictionary, get_entry, get_name
from ...core.constants import NAMED_TARGETS
from ...core.pdf_names import (
    AA,
    NA,
    PA,
    A,
    Dest,
    Flags,
    Hide,
    Next,
    OpenAction,
    S,
    T,
    Type,
    U,
)
from .detach import is_detached
from .graph import FieldGraph
from .names import get_full_name

# ResetForm and SubmitForm flag bit: act on every field except the named ones
_INCLUDE_EXCLUDE = 1 << 0


@contextmanager
def keep_action_targets(writer: PdfWriter, graph: FieldGraph) -> Iterator[None]:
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
        graph (FieldGraph): Its fields before the rename.

    Yields:
        None: Control returns to the block.
    """
    fields = [(node.obj, get_full_name(node.obj)) for node in graph.nodes.values()]
    yield

    # an ordered dict for each old name, whose keys are its new names
    names: dict[str, dict[str, None]] = {}
    for field, name in fields:
        names.setdefault(name, {})[get_full_name(field)] = None
    if all(list(new) == [old] for old, new in names.items()):
        return

    for action, key, targets in find_actions(writer.root_object).targets:
        _rename_targets(action, key, targets, names)


def _rename_targets(
    action: DictionaryObject,
    key: str,
    targets: list,
    names: dict[str, dict[str, None]],
) -> None:
    """
    Gives the targets of a form action their new names.

    Args:
        action (DictionaryObject): The ResetForm, SubmitForm, or Hide action.
        key (str): The entry that names its targets, `/Fields` or `/T`.
        targets (list): Its targets, as `find_actions` lists them.
        names (dict[str, dict[str, None]]): The new names of each old name,
            in order.
    """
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


def find_actions(root: DictionaryObject) -> _FormActions:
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
    additional: dict[int, tuple[DictionaryObject, list]] = {}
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
            _record_action_entry(
                obj, key, value.get_object(), entries, chains, additional
            )
            stack.append(value)

    return _FormActions(entries, *_list_actions(entries, chains), additional)


def _record_action_entry(
    obj: DictionaryObject,
    key: str,
    target: object,
    entries: list,
    chains: list,
    additional: dict[int, tuple[DictionaryObject, list]],
) -> None:
    """
    Records an entry of a dictionary that holds or chains actions.

    Args:
        obj (DictionaryObject): The dictionary.
        key (str): The entry's key.
        target (object): The entry's value, with references resolved.
        entries (list): The `(dictionary, key)` pairs of the entries that hold
            actions, extended in place.
        chains (list): The actions with a `/Next` entry, extended in place.
        additional (dict[int, tuple[DictionaryObject, list]]): Each `/AA`
            dictionary with the dictionaries that hold it, keyed by its `id`,
            extended in place.
    """
    if key == Next and S in obj:
        chains.append(obj)
    elif key in (A, OpenAction, NA, PA) and isinstance(target, DictionaryObject):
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
        kind = get_name(action, S)
        key = NAMED_TARGETS.get(kind) if kind is not None else None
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


def remove_action_targets(
    actions: _FormActions, detached: dict[int, DictionaryObject], names: set
) -> None:
    """
    Removes removed fields from the form actions that name them.

    ResetForm and SubmitForm actions name fields in `/Fields`, and Hide
    actions name fields and annotations in `/T`, by reference or by fully
    qualified name. Every action found by `find_actions` is searched. A
    reference to a detached object, or to a descendant of one, is removed,
    and so is a name in `names`. The action gets a new array of its remaining
    targets, so an array shared with other objects, such as a field's
    `/Kids`, is not changed by it.

    An empty `/Fields` makes ResetForm and SubmitForm act on every field, and
    a Hide action without targets has nothing to act on, so an action that
    would be left without targets stops acting instead: it becomes a no-op in
    place, as described in `_make_no_op`. A ResetForm or SubmitForm action
    that acts on every field except the ones it names (`_INCLUDE_EXCLUDE`) is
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
        detached (dict[int, DictionaryObject]): Detached fields and widgets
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
    deleted = _add_released_actions(actions, inert, live)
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


def _add_released_actions(actions: _FormActions, inert: set, live: set) -> set:
    """
    Adds the `/A` actions to delete with the `/AA` `/U` triggers that are deleted.

    Args:
        actions (_FormActions): The actions, found before removal.
        inert (set): The `id` of each action whose entries are deleted.
        live (set): The `id` of each action that acts, or from which one
            that acts can be reached through `/Next`.

    Returns:
        set: `inert`, with the `id` of each `/A` action of a dictionary whose
            `/U` trigger is deleted, unless it is live.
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
    return deleted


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
    detached: dict[int, DictionaryObject],
    names: set,
) -> bool:
    """
    Removes removed fields from the targets of one form action.

    Args:
        action (DictionaryObject): A ResetForm, SubmitForm, or Hide action.
        key (str): The entry that names its targets.
        targets (list): Its targets, listed before removal.
        detached (dict[int, DictionaryObject]): Detached fields and widgets
            keyed by `id`.
        names (set): The fully qualified names of the removed fields.

    Returns:
        bool: True if the action would be left without targets and must
            stop acting instead, as described in `remove_action_targets`.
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
        get_name(action, S) == Hide
        or not (isinstance(flags, int) and flags & _INCLUDE_EXCLUDE)
    ):
        return True

    action[NameObject(key)] = ArrayObject(remaining)
    return False


def _is_removed_target(
    target: object, detached: dict[int, DictionaryObject], names: set
) -> bool:
    """
    Checks whether a form action's target is a removed field.

    Args:
        target (object): A resolved target, such as a field or a name.
        detached (dict[int, DictionaryObject]): Detached fields and widgets
            keyed by `id`.
        names (set): The fully qualified names of the removed fields.

    Returns:
        bool: True if `target` names a removed field, or is a detached object
            or a descendant of one.
    """
    if isinstance(target, str):
        return str(target) in names

    return is_detached(target, detached)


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
    preceding: dict[int, list] = {}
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
        get_name(action, S) == Hide and isinstance(targets, ArrayObject) and not targets
    )
