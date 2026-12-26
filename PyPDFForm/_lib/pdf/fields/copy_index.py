"""
Index the entries of the field tree by title, rectangle, page and content, so
that `CopyFinder` can find the copy of an object stored inline, and merge an
inline object into its copy.
"""

import math
import struct
import sys
from itertools import repeat

from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
)

from ...backends.pypdf.adapter import get_array, get_dictionary
from ...core.pdf_names import AA, P, Rect, T


def merge_inline(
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


# a string or a key counts once more toward the limit for every this many
# characters
_CHARACTERS_PER_VALUE = 64
# the bucket of entries whose /T isn't indexed, as title_key describes
UNINDEXED = object()
# a value that value_key doesn't tell apart from other such values
_OTHER_VALUE = ("other",)


class Bucket:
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
        self.members: dict[int, list] = {}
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


# The copy finder reads these indexes directly.
class WidgetCopies:  # pylint: disable=too-few-public-methods
    """
    The possible copies of page widgets among a container's entries with
    one `/T`.

    These are the widget annotations that are on no page and not used for a
    page widget yet, which `eligible` holds. `groups` maps `(rect, page)` to
    those whose `/Rect` is `rect` and whose `/P` is the page `page`, and
    `(rect, None)` to those without `/P`, as the tiers of
    `share_inline_objects` need. `contents` maps such a pair to the entries
    of its group by the key that `CopyFinder._content` gives, so that an
    inline object is compared only with those that can be equal to it. A
    group's entries get their keys only once a lookup finds more than one in
    it, and one of them that its container lists once, since only then is a
    copy picked by its content.
    """

    def __init__(self, generation: int) -> None:
        """
        Creates empty groups.

        Args:
            generation (int): The `CopyFinder` generation they are built
                in. When it changes, they are built again.
        """
        super().__init__()
        self.generation = generation
        self.eligible = Bucket()
        self.groups: dict[tuple, Bucket] = {}
        self.contents: dict[tuple, dict[frozenset, Bucket]] = {}


class ContainerIndex:
    """
    The indirect dictionary entries of a `/Kids` or `/Fields` array, by `/T`.

    Only such entries can be copies. The index is built once and kept up to
    date as `CopyFinder` adds entries to the array. A `/T` never changes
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
        self.titles: dict[object, Bucket] = {}
        self.others = Bucket()
        self.widgets: dict[object, WidgetCopies] = {}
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
        key = title_key(obj.get(T))
        if key is UNINDEXED:
            self.others.add(entry)
            return
        bucket = self.titles.get(key)
        if bucket is None:
            bucket = self.titles[key] = Bucket()
        bucket.add(entry)


def title_key(title: object) -> object:
    """
    Gets the key that `ContainerIndex` indexes a `/T` by.

    A text or byte string, a null, and a missing `/T` are keys themselves,
    since their hashes agree with their equality and are randomized for
    strings. Other values, which a valid field doesn't have, aren't indexed:
    an array can't be hashed, and numbers can be chosen to have the same
    hash, which would make the index slow.

    Args:
        title (object): The raw `/T`, or None when it is missing.

    Returns:
        object: The key, or `UNINDEXED`.
    """
    if title is None or isinstance(title, (str, bytes, NullObject)):
        return title
    return UNINDEXED


def count_values(value: object, cap: int) -> int:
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
        item = next(stack[-1], None)
        if item is None:
            stack.pop()
            continue
        key, each = item
        size += 1 + characters(key) + characters(each)
        if isinstance(each, dict):
            stack.append(iter(dict.items(each)))
        elif isinstance(each, list):
            stack.append(zip(repeat(None), each))

    return size


def characters(value: object) -> int:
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


def get_page_tiers(obj: DictionaryObject) -> list:
    """
    Gets the pages a possible copy of a widget can be grouped under.

    Args:
        obj (DictionaryObject): The possible copy.

    Returns:
        list: Its `/P` when that is a reference, and None when it has no page
            dictionary, in that order.
    """
    tiers = []
    if isinstance(obj.get(P), IndirectObject):
        tiers.append(obj.get(P))
    if get_dictionary(obj, P) is None:
        tiers.append(None)
    return tiers


def rect_key(rect: list[float]) -> bytes | None:
    """
    Gets the key that `WidgetCopies` groups a `/Rect` by.

    Two rectangles get the same key exactly when they are equal, with `-0.0`
    equal to `0.0`. Their numbers are packed into bytes, whose hashes,
    unlike those of numbers, are randomized.

    Args:
        rect (list[float]): The rectangle, as `get_rect` gives it.

    Returns:
        bytes | None: The key, or None when a number is not a number,
            since such a rectangle is equal to none.
    """
    if any(math.isnan(each) for each in rect):
        return None
    return struct.pack(f"<{len(rect)}d", *(each + 0.0 for each in rect))


def value_key(value: object) -> object:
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


def reference_key(reference: IndirectObject) -> tuple:
    """
    Gets a key that is the same for references that are equal.

    Args:
        reference (IndirectObject): The reference.

    Returns:
        tuple: Its object number, generation, and the `id` of its PDF, which
            `IndirectObject.__eq__` compares.
    """
    return reference.idnum, reference.generation, id(reference.pdf)


def get_rect(annot: DictionaryObject) -> list:
    """
    Gets the `/Rect` of an annotation as numbers.

    Args:
        annot (DictionaryObject): The annotation.

    Returns:
        list: The rectangle's coordinates, or an empty list without one.
    """
    return [float(each.get_object()) for each in get_array(annot, Rect)]
