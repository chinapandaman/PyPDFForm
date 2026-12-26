"""
Find the copy in the field tree of each widget and parent field stored inline,
within a limit on the values that finding them reads.
"""

from collections.abc import Callable, Iterable
from typing import cast

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

from ...backends.pypdf.adapter import get_array, get_dictionary
from ...core.constants import UNINDEXED
from ...core.pdf_names import AcroForm, Annots, Fields, Kids, P, Parent, Rect, T
from .copy_index import (
    Bucket,
    ContainerIndex,
    WidgetCopies,
    characters,
    count_values,
    get_page_tiers,
    get_rect,
    merge_inline,
    rect_key,
    reference_key,
    title_key,
    value_key,
)
from .graph import is_widget_annotation

# the limit on the values that finding the copies of inline objects reads,
# as share_inline_objects describes: a floor, and this much more for each
# inline object and each entry of each container searched
_MATCHING_WORK_FLOOR = 100_000
_MATCHING_WORK_PER_OBJECT = 64
_UNSET = object()


class _MatchingLimitError(Exception):
    """
    Raised when finding copies has counted more values than the limit allows.
    """


class CopyFinder:
    """
    Finds the copies that `share_inline_objects` reuses, using indexes.

    It finds the same entries as comparing the inline object with every
    entry of its container would, as the docstring of `share_inline_objects`
    describes. Each container is indexed by `/T` once, as `ContainerIndex`
    describes, and the possible copies of page widgets are grouped further,
    as `WidgetCopies` describes. A container lists the same entry any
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
    can go through, as `count_values` counts them. Values are counted before they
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
        self._where: dict[int, dict[int, Bucket]] = {}
        self._indexes: dict[int, ContainerIndex] = {}
        self._kids: dict[int, tuple[ArrayObject, set]] = {}
        self._generation = 0
        self._objects = 0
        self._allowance = 0
        self._work = 0
        self._stopped = False

    def find_widget_copy(
        self, widget: DictionaryObject, page: IndirectObject
    ) -> tuple[ArrayObject, IndirectObject | None]:
        """
        Finds the copy of an inline page widget.

        Args:
            widget (DictionaryObject): The inline widget annotation.
            page (IndirectObject): The page whose `/Annots` lists the widget.

        Returns:
            tuple[ArrayObject, IndirectObject | None]: The container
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
    ) -> tuple[ArrayObject, IndirectObject | None]:
        """
        Finds the copy of an inline parent field.

        Args:
            parent (DictionaryObject): The inline parent field.
            child (IndirectObject): The child whose `/Parent` it is.

        Returns:
            tuple[ArrayObject, IndirectObject | None]: The container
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
                copy doesn't take, as `merge_inline` describes.
        """
        obj = cast("DictionaryObject", copy.get_object())
        could_be_copy = self._may_be_copy(obj, copy)
        merge_inline(obj, parent, (Kids,))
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
            kids[1].add(reference_key(reference))
        self.changed(cast("DictionaryObject", reference.get_object()), reference)

    def _run(self, find: Callable[[], IndirectObject | None]) -> IndirectObject | None:
        """
        Runs a lookup for one inline object, unless the limit was reached.

        Args:
            find (Callable[[], IndirectObject | None]): The lookup.

        Returns:
            IndirectObject | None: The copy it finds, or None when the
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

    def _equal(self, value: object, other: object, sizes: dict[int, int]) -> bool:
        """
        Compares two values, counting what the comparison can go through.

        `other` is counted, as `count_values` counts it, the first time a lookup
        compares it, so a lookup that compares nothing doesn't count it. The
        comparison goes through at most as many values as the smaller of the
        two has, so `value` is counted only up to the size of `other`, once
        for counting it and once for the comparison.

        Args:
            value (object): A raw value of an entry.
            other (object): A raw value of the inline object.
            sizes (dict[int, int]): The sizes of the values of the inline
                object that the lookup counted, by `id`, which this adds to.

        Returns:
            bool: Whether `value == other`.

        Raises:
            _MatchingLimitError: When counting `other`, or the comparison,
                could go past the limit, before either goes through it.
        """
        other_size = sizes.get(id(other))
        if other_size is None:
            other_size = sizes[id(other)] = count_values(other, self._remaining())
            self._spend(other_size)
        cap = min(other_size, self._remaining() // 2)
        self._spend(2 * count_values(value, cap))
        return value == other

    def _rect(
        self, annot: DictionaryObject, cache: dict[int, list] | None = None
    ) -> list:
        """
        Gets the `/Rect` of an annotation, counting each number as it is read.

        Args:
            annot (DictionaryObject): The annotation.
            cache (dict[int, list] | None): The rectangles that a lookup
                read, by `id`, which this reads from and adds to, or None to
                read it again. Defaults to None.

        Returns:
            list: The rectangle, as `get_rect` gives it.

        Raises:
            _MatchingLimitError: When its numbers go past the limit.
        """
        if cache is not None and id(annot) in cache:
            return cache[id(annot)]
        self._spend()
        for each in get_array(annot, Rect):
            self._spend(count_values(each.get_object(), self._remaining()))
        rect = get_rect(annot)
        if cache is not None:
            cache[id(annot)] = rect
        return rect

    def _content(self, obj: DictionaryObject) -> frozenset:
        """
        Gets a key that is the same for dictionaries that are equal.

        Dictionaries with different keys are not equal, and `WidgetCopies`
        compares an inline widget only with the entries whose key is the
        same, since others can't be equal to it. Each entry is counted as it
        is read, with its key and a string value, which are hashed.

        Args:
            obj (DictionaryObject): The dictionary.

        Returns:
            frozenset: Each key of `obj` with its value, as `value_key`
                gives it.

        Raises:
            _MatchingLimitError: When its entries go past the limit.
        """
        self._spend()
        items = []
        for key, value in obj.items():
            self._spend(1 + characters(key) + characters(value))
            items.append((key, value_key(value)))
        return frozenset(items)

    def _index(self, container: ArrayObject) -> ContainerIndex:
        """
        Gets the index of a container, building it the first time.

        Building it adds `_MATCHING_WORK_PER_OBJECT` for each entry to the
        limit, so that the first lookup can group the entries.

        Args:
            container (ArrayObject): The container.

        Returns:
            ContainerIndex: Its index.
        """
        index = self._indexes.get(id(container))
        if index is None:
            index = ContainerIndex(container)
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
            set: The `reference_key` of each indirect entry.
        """
        if not kids:
            return set()
        cached = self._kids.get(id(kids))
        if cached is None:
            cached = (
                kids,
                {reference_key(kid) for kid in kids if isinstance(kid, IndirectObject)},
            )
            self._kids[id(kids)] = cached
        return cached[1]

    def _find_widget_copy(
        self, container: ArrayObject, widget: DictionaryObject, page: IndirectObject
    ) -> IndirectObject | None:
        """
        Finds the copy of an inline page widget in a container.

        Args:
            container (ArrayObject): The container.
            widget (DictionaryObject): The inline widget annotation.
            page (IndirectObject): The page whose `/Annots` lists the widget.

        Returns:
            IndirectObject | None: The copy, or None when the match is not
                unique.
        """
        index = self._index(container)
        key = title_key(widget.get(T))
        if key is UNINDEXED:
            return self._find_unindexed_widget_copy(index.others, widget, page)

        copies, rect = self._get_widget_copies(index, key, widget)
        if not copies.eligible.total:
            return None
        if rect is _UNSET:
            rect = rect_key(self._rect(widget))
        for tier in (page, None):
            group = copies.groups.get((rect, tier))
            if group is not None and group.total:
                return self._pick_from_group(copies, (rect, tier), group, widget)

        return None

    def _pick_from_group(
        self,
        copies: WidgetCopies,
        key: tuple,
        group: Bucket,
        widget: DictionaryObject,
    ) -> IndirectObject | None:
        """
        Picks the copy of an inline page widget among the entries of a group.

        The entries are compared by content only when one of them can be the
        only entry equal to the widget: a container lists it once, and its
        content key is the widget's.

        Args:
            copies (WidgetCopies): The groups the group belongs to.
            key (tuple): The group's `(rect, page)` pair.
            group (Bucket): The group, which isn't empty.
            widget (DictionaryObject): The inline widget annotation.

        Returns:
            IndirectObject | None: The only entry, or else the only one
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
        self, copies: WidgetCopies, key: tuple, group: Bucket
    ) -> dict[frozenset, Bucket]:
        """
        Gets the entries of a group by their content, the first time it is
        needed.

        Args:
            copies (WidgetCopies): The groups the group belongs to.
            key (tuple): The group's `(rect, page)` pair.
            group (Bucket): The group, which has more than one entry.

        Returns:
            dict[frozenset, Bucket]: The entries by the key that `_content`
                gives.
        """
        contents = copies.contents.get(key)
        if contents is None:
            contents = {}
            for idnum, (count, reference) in group.members.items():
                content = self._content(
                    cast("DictionaryObject", reference.get_object())
                )
                bucket = contents.get(content)
                if bucket is None:
                    bucket = contents[content] = Bucket()
                self._register(bucket, idnum, reference, count)
            copies.contents[key] = contents
        return contents

    def _get_widget_copies(
        self, index: ContainerIndex, key: object, widget: DictionaryObject
    ) -> tuple[WidgetCopies, object]:
        """
        Gets the possible copies of page widgets with one `/T`.

        They are grouped the first time, and again after an entry that can
        be a copy changed, releasing the groups they replace. Each `/Rect` is
        read in the container's order, and the widget's after the first one,
        as comparing the widget with each entry would.

        Args:
            index (ContainerIndex): The container's index.
            key (object): The `/T`, as `title_key` gives it.
            widget (DictionaryObject): The inline widget annotation.

        Returns:
            tuple[WidgetCopies, object]: The groups, and the widget's
                `/Rect` as `rect_key` gives it, or `_UNSET` when it wasn't
                read.
        """
        copies = index.widgets.get(key)
        if copies is not None and copies.generation == self._generation:
            return copies, _UNSET

        if copies is not None:
            self._release(copies)
        copies = WidgetCopies(self._generation)
        rect = _UNSET
        bucket = index.titles.get(key)
        for idnum, (count, reference) in bucket.members.items() if bucket else ():
            self._spend()
            obj = cast("DictionaryObject", reference.get_object())
            if not self._may_be_copy(obj, reference):
                continue
            copy_rect = rect_key(self._rect(obj))
            if rect is _UNSET:
                rect = rect_key(self._rect(widget))
            self._register(copies.eligible, idnum, reference, count)
            if copy_rect is None:
                continue
            for tier in get_page_tiers(obj):
                self._add_to_group(
                    copies.groups, (copy_rect, tier), idnum, reference, count
                )

        index.widgets[key] = copies
        return copies, rect

    def _add_to_group(
        self,
        groups: dict[tuple, Bucket],
        key: tuple,
        idnum: int,
        reference: IndirectObject,
        count: int,
    ) -> None:
        """
        Adds an entry to the group of a `(rect, page)` pair, creating it if needed.

        Args:
            groups (dict[tuple, Bucket]): The groups.
            key (tuple): The pair.
            idnum (int): The entry's object number.
            reference (IndirectObject): The entry's reference.
            count (int): The number of times the container lists the entry.
        """
        group = groups.get(key)
        if group is None:
            group = groups[key] = Bucket()
        self._register(group, idnum, reference, count)

    def _register(
        self, bucket: Bucket, idnum: int, reference: IndirectObject, count: int
    ) -> None:
        """
        Adds an entry to a group, so that `claim` can remove it.

        Args:
            bucket (Bucket): The group.
            idnum (int): The entry's object number.
            reference (IndirectObject): The entry.
            count (int): How often the container lists it.
        """
        bucket.add(reference, count)
        self._where.setdefault(idnum, {})[id(bucket)] = bucket

    def _release(self, copies: WidgetCopies) -> None:
        """
        Removes the groups that are built again from what `claim` updates.

        This goes through each entry once more than building them did, so
        it isn't counted again.

        Args:
            copies (WidgetCopies): The groups that are replaced.
        """
        buckets = [copies.eligible, *copies.groups.values()]
        for contents in copies.contents.values():
            buckets += contents.values()
        for bucket in buckets:
            for idnum in bucket.members:
                self._where.get(idnum, {}).pop(id(bucket), None)

    def _find_unindexed_widget_copy(
        self, bucket: Bucket, widget: DictionaryObject, page: IndirectObject
    ) -> IndirectObject | None:
        """
        Finds the copy of an inline page widget whose `/T` isn't indexed.

        The widget is compared with every entry whose `/T` isn't indexed
        either, since only those can have an equal `/T`.

        Args:
            bucket (Bucket): The entries whose `/T` isn't indexed.
            widget (DictionaryObject): The inline widget annotation.
            page (IndirectObject): The page whose `/Annots` lists the widget.

        Returns:
            IndirectObject | None: The copy, or None when the match is not
                unique.
        """
        tiers: list[Callable[[DictionaryObject], bool]] = [
            lambda copy: copy.get(P) == page,
            lambda copy: get_dictionary(copy, P) is None,
        ]
        sizes: dict[int, int] = {}
        rects: dict[int, list] = {}
        for matches in tiers:
            found = []
            for count, reference in bucket.members.values():
                self._spend()
                copy = cast("DictionaryObject", reference.get_object())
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
    ) -> IndirectObject | None:
        """
        Finds the copy of an inline parent field in a container.

        Args:
            container (ArrayObject): The container.
            parent (DictionaryObject): The inline parent field.
            child (IndirectObject): The child whose `/Parent` it is.

        Returns:
            IndirectObject | None: The copy, or None when the match is not
                unique.
        """
        index = self._index(container)
        key = title_key(parent.get(T))
        bucket = index.others if key is UNINDEXED else index.titles.get(key)
        if bucket is None:
            return None

        child_key = reference_key(child)
        sizes: dict[int, int] = {}
        found = []
        for count, reference in bucket.members.values():
            self._spend()
            copy = cast("DictionaryObject", reference.get_object())
            if (
                key is not UNINDEXED or self._equal(copy.get(T), parent.get(T), sizes)
            ) and child_key in self._kid_keys(get_array(copy, Kids)):
                found.append((count, reference))

        return self._pick(found, parent) if found else None

    def _pick(self, found: list[tuple], obj: DictionaryObject) -> IndirectObject | None:
        """
        Picks the copy among the matching entries.

        Args:
            found (list[tuple]): The count and reference of each matching
                entry.
            obj (DictionaryObject): The inline object.

        Returns:
            IndirectObject | None: The only matching entry, or else the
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
    ) -> IndirectObject | None:
        """
        Picks the entry equal to an inline object, if it is the only one.

        It stops comparing once a second entry is equal, since then none is
        picked.

        Args:
            members (Iterable): The count and reference of each entry that
                can be equal to `obj`.
            obj (DictionaryObject): The inline object.

        Returns:
            IndirectObject | None: The entry, or None when no entry, or
                more than one, is equal to `obj`.
        """
        sizes: dict[int, int] = {}
        total = 0
        result = None
        for count, reference in members:
            if self._equal(reference.get_object(), obj, sizes):
                total += count
                if total > 1:
                    return None
                result = reference

        return result
