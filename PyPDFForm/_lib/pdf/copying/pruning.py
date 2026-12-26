"""
Prune the kids of fields whose widgets are copied only in part, and renumber the
states and values of the button fields that remain.
"""

from typing import Any, cast

from pypdf.generic import ArrayObject, DictionaryObject, NameObject, StreamObject

from ...backends.pypdf.adapter import get_entry
from ...core.errors import UnsupportedFeatureValueError, field_label, name_field
from ...core.pdf_names import (
    AP,
    AS,
    DV,
    FT,
    Btn,
    D,
    Kids,
    N,
    Off,
    Opt,
    Parent,
    R,
    Subtype,
    T,
    V,
    Widget,
)
from .selection import PlanSelection


class ParentCycleError(UnsupportedFeatureValueError):
    """
    A `/Parent` chain with a cycle, reached while copying a page.

    It is an `UnsupportedFeatureError` and also a `ValueError`. Its message
    names a field with a name by its name, its key without full names.
    `full_name_message` names the field by its full name instead, so a caller
    whose keys are full names can give that message without copying the page
    again.

    Attributes:
        full_name_message (str | None): The message naming the field by the
            full name that `ClonePlan`'s `get_full_name` gives, or None when
            the field has no name or `get_full_name` wasn't given.
    """

    full_name_message: str | None = None


class KidsPruning(PlanSelection):
    """
    Prunes the kids of fields whose widgets are copied only in part.

    A button field's positional states, values and `/Opt` are renumbered to
    match the kids that remain.
    """

    def prune_kids(self, field: DictionaryObject, page_number: int) -> None:
        """
        Removes kids that are not cloned from a field's `/Kids`.

        The field gets a new `/Kids` array, so the original array stays intact
        for anything else that refers to it, such as an action's `/Fields`,
        and is still checked there. For a button field whose kids are widgets and whose
        `/Opt`, inherited or not, has one entry per kid, the field gets its own `/Opt` with the
        entries of the remaining kids, and their positional states are
        renumbered with `_renumber_states`.

        Args:
            field (DictionaryObject): A source dictionary with `/Kids`.
            page_number (int): The 1-based source page being guarded.

        Raises:
            ParentCycleError: If an inherited entry the field needs is looked
                up along a `/Parent` chain with a cycle before it is found.
                When the field has a name, the message names it by its name,
                and `full_name_message` by its full name if `get_full_name`
                was given.
        """
        kids = cast("ArrayObject", field[Kids])
        keep = [index for index, kid in enumerate(kids) if not self.is_excluded(kid)]
        if len(keep) == len(kids):
            return

        try:
            options = _get_inherited(field, Opt, page_number, ArrayObject())
            if (
                _get_inherited(field, FT, page_number) == Btn
                and len(options) == len(kids)
                and all(get_entry(kid.get_object(), Subtype) == Widget for kid in kids)
            ):
                _renumber_states(
                    field,
                    [kids[index].get_object() for index in keep],
                    keep,
                    page_number,
                )
                field[NameObject(Opt)] = ArrayObject(options[index] for index in keep)
        except ParentCycleError as error:
            name = get_entry(field, T)
            if name is not None:
                if self._get_full_name is not None:
                    # before the message names the field by its name
                    full_label = field_label(self._get_full_name(field))
                    error.full_name_message = f"{full_label}: {error}"
                name_field(error, field_label(name))
            raise
        field[NameObject(Kids)] = ArrayObject(kids[index] for index in keep)


def _get_inherited(
    field: DictionaryObject, key: str, page_number: int, default: Any = None
) -> Any:
    """
    Gets an entry of a field or of the nearest dictionary above it that has one.

    It follows the `/Parent` chain as pypdf's `get_inherited` does, but
    raises `ValueError` rather than pypdf's `LimitReachedError` when the
    chain reaches a dictionary a second time before the entry is found. An
    entry found before that is returned, so the same pages are copied. A
    null entry is absent, as ISO 32000-1 specifies, so the lookup continues
    past it. A `/Parent` that doesn't resolve to a dictionary, such as a
    number, null, or a reference to a missing object, which ISO 32000-1
    treats as null, ends the chain.

    Args:
        field (DictionaryObject): A source field.
        key (str): The entry to look up, such as `/Opt`.
        page_number (int): The 1-based source page being guarded.
        default (Any): The value when no dictionary in the chain has the
            entry. Defaults to None.

    Returns:
        Any: The entry's value, or `default`.

    Raises:
        ParentCycleError: If the `/Parent` chain has a cycle before the
            entry is found. It doesn't name the field yet.
    """
    seen = set()
    node: Any = field
    while isinstance(node, DictionaryObject):
        if id(node) in seen:
            msg = (
                f"Cannot copy page {page_number}: the /Parent chain of the "
                "field has a cycle."
            )
            raise ParentCycleError(msg)
        seen.add(id(node))
        if get_entry(node, key) is not None:
            return node[key]
        parent = node.get(Parent)
        node = parent.get_object() if parent is not None else None
    return default


def _renumber_states(
    field: DictionaryObject,
    kids: list[DictionaryObject],
    keep: list[int],
    page_number: int,
) -> None:
    """
    Renumbers positional states after a button field's `/Kids` are pruned.

    With `/Opt`, a kid's on-state may be its position in `/Kids`, such as
    `/0` or `/1`. Those names are renumbered to the new positions in each
    remaining kid's `/AS` and normal, rollover, and down appearance
    dictionaries. Each remaining kid gets its own `/AP` dictionary with
    renamed copies of those state dictionaries, so dictionaries shared with
    other fields are not changed. Appearance streams stay shared, and kids
    or appearance types of this field that shared a state dictionary share
    its copy (see `_rename_appearances`). The copies hold the same values as
    the originals, which the guard walks. The field's `/V` and `/DV`, inherited or
    not, are renumbered on the field itself. One naming the position of a
    removed kid is deleted from the field, or set to `/Off` when an
    ancestor would otherwise still supply a value. Other state names are
    kept.

    Args:
        field (DictionaryObject): The button field.
        kids (list[DictionaryObject]): The remaining kids, in order.
        keep (list[int]): The original positions of the remaining kids.
        page_number (int): The 1-based source page being guarded.

    Raises:
        ValueError: If the field's `/V` or `/DV` is looked up along a
            `/Parent` chain with a cycle before it is found.
    """
    states = {
        NameObject(f"/{old}"): NameObject(f"/{new}") for new, old in enumerate(keep)
    }
    _renumber_values(field, states, page_number)

    copies: dict[int, tuple[DictionaryObject, DictionaryObject]] = {}
    for kid in kids:
        if AS in kid and kid[AS] in states:
            kid[NameObject(AS)] = states[cast("NameObject", kid[AS])]
        if AP in kid:
            kid[NameObject(AP)] = _rename_appearances(
                cast("DictionaryObject", kid[AP]), states, copies
            )


def _renumber_values(
    field: DictionaryObject,
    states: dict[NameObject, NameObject],
    page_number: int,
) -> None:
    """
    Renumbers a button field's positional `/V` and `/DV`, inherited or not.

    Each is set on the field itself. One naming the position of a removed
    kid is deleted from the field, or set to `/Off` when an ancestor would
    otherwise still supply a value.

    Args:
        field (DictionaryObject): The button field.
        states (dict[NameObject, NameObject]): The renumbered states.
        page_number (int): The 1-based source page being guarded.

    Raises:
        ValueError: If the field's `/V` or `/DV` is looked up along a
            `/Parent` chain with a cycle before it is found.
    """
    for key in (V, DV):
        value = _get_inherited(field, key, page_number)
        if not (isinstance(value, NameObject) and value[1:].isdigit()):
            continue
        if value in states:
            field[NameObject(key)] = states[value]
            continue
        if key in field:
            del field[key]
        if _get_inherited(field, key, page_number) is not None:
            field[NameObject(key)] = NameObject(Off)


def _rename_appearances(
    appearances: DictionaryObject,
    states: dict[NameObject, NameObject],
    copies: dict[int, tuple[DictionaryObject, DictionaryObject]],
) -> DictionaryObject:
    """
    Copies a kid's appearance dictionary with renamed state dictionaries.

    The normal, rollover, and down entries that are state dictionaries are
    replaced with copies whose keys are renamed by `states`. A state
    dictionary already copied for another kid or entry of the same field
    reuses that copy. Appearance streams, including entries that are a
    single stream, are kept as they are.

    Args:
        appearances (DictionaryObject): The kid's `/AP` dictionary.
        states (dict[NameObject, NameObject]): The renamed states.
        copies (dict[int, tuple[DictionaryObject, DictionaryObject]]): The
            state dictionaries copied so far for the field, with their
            originals kept alive, keyed by the originals' `id`.

    Returns:
        DictionaryObject: The new `/AP` dictionary.
    """
    result = DictionaryObject({key: appearances.raw_get(key) for key in appearances})
    for key in (N, R, D):
        if key not in result:
            continue
        state = result[key]
        if not isinstance(state, DictionaryObject) or isinstance(state, StreamObject):
            continue
        if id(state) not in copies:
            entries = [(name, state.raw_get(name)) for name in state]
            copies[id(state)] = (
                state,
                DictionaryObject(
                    {name: value for name, value in entries if name not in states}
                    | {states[name]: value for name, value in entries if name in states}
                ),
            )
        result[NameObject(key)] = copies[id(state)][1]
    return result
