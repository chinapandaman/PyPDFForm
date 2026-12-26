"""
Copy pages, annotations and form catalogs into a destination PDF.

A `ClonePlan` maps source page and catalog references to the writer. A merge
also transfers field roots and calculation references through the same
`SourceCopies` as pages and resources. Extraction and field creation select
only the annotations needed in the destination. All edits happen on working
copies so one reader can supply independent outputs.
"""

from collections.abc import Iterable
from typing import Any, cast

from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    StreamObject,
)

from ...backends.pypdf.adapter import get_entry
from ...core.errors import UnsupportedFeatureValueError
from ...core.pdf_names import CO, AcroForm, Annot, Annots, D, Fields, Kids, Type
from .named_targets import NamedTargets
from .pruning import KidsPruning
from .selection import get_destination_key


class ClonePlan(NamedTargets, KidsPruning):
    """
    Maps references for one input and guards objects before the writer copies them.

    A whole-document merge uses the plan for page content, annotations, form
    fonts, extensions, field roots and calculation order. A partial copy uses
    the same checks for each structure it keeps.

    The plan is built from the working copies of one source PDF, and it
    changes those copies before they are cloned, never the source reader.
    Every annotation listed by a selected page is cloned unless
    `select` rejects it or it is a link whose destination is not a selected
    page. A destination is explicit or named, as `NamedDestinations` finds
    it. Before cloning:

    * References to selected pages become their mapped references, and
      references to the document catalog become the writer's catalog. An
      annotation's own `/P` is first pointed at the page that lists it.
    * A link's `/Dest` or a GoTo action's `/D` that names a destination
      becomes that destination, since the writer doesn't have the source's
      names. A name without a destination is kept.
    * Fields get new `/Kids` arrays without annotations that are not cloned
      and fields whose widgets are all not cloned, so a field shared with other
      pages keeps only the cloned part of its hierarchy. A button field's
      `/Opt` and positional on-states are updated to match its remaining kids.
      Pruning a field raises a `ParentCycleError`, also a `ValueError`, when
      an entry it needs, such as an inherited `/Opt`, is looked up along a
      `/Parent` chain that reaches a cycle before the entry is found.
    * GoTo actions whose destination is an excluded page are removed,
      together with any actions chained after them.
    * Any other reference to an excluded page, the page tree, the AcroForm
      dictionary, an annotation that is not cloned, or a field whose widgets are
      all not cloned raises `ValueError` instead of copying excluded content.
      This includes fields that ResetForm, SubmitForm, and Hide actions name by
      fully qualified name.
    """

    _REMOVE = object()

    def _check(self, value: Any, path: str, page_number: int | None) -> Any:
        """
        Decides what happens to one entry of an object being guarded.

        Args:
            value (Any): The raw entry value.
            path (str): The entry's location, for error messages.
            page_number (int | None): Source page, or None for a merge catalog.

        Returns:
            Any: `_REMOVE` to remove the entry, a replacement reference, or None
                to keep it.

        Raises:
            ValueError: If the entry refers to excluded content.
        """
        if (
            isinstance(value, IndirectObject)
            and value.pdf is self._source
            and value.idnum in self._references
        ):
            return self._references[value.idnum]
        if self.is_excluded(value):
            self.reject(path, page_number)

        action = value.get_object()
        if (
            isinstance(action, DictionaryObject)
            and get_destination_key(action) == D
            and self.get_destination_page(action.raw_get(D)) in self._excluded_pages
        ):
            return self._REMOVE
        return None

    def guard(
        self,
        root: DictionaryObject,
        path: str,
        page_number: int | None,
        skip: Iterable[str] = (),
    ) -> None:
        """
        Applies the plan to every source object reachable from a root object.

        Args:
            root (DictionaryObject): The object to start from.
            path (str): The root's location, for error messages.
            page_number (int | None): One-based source page. Passing None
                disables pruning of field `/Kids`. Use it only for catalog
                checks when the merge keeps every page of the input.
            skip (Iterable[str]): Keys of the root that are not followed.

        Raises:
            ValueError: If a reachable object refers to excluded content,
                or a field to prune has a `/Parent` cycle before an entry it
                inherits.
        """
        stack: list[tuple[Any, str]] = [(root, path)]
        while stack:
            obj, path = stack.pop()
            if id(obj) in self._visited:
                continue
            self._visited[id(obj)] = obj

            if isinstance(obj, DictionaryObject):
                children = self._guard_dictionary(
                    obj, path, page_number, skip if obj is root else ()
                )
            else:
                children = self._guard_array(obj, path, page_number)
            stack.extend(children)

    def _guard_dictionary(
        self,
        obj: DictionaryObject,
        path: str,
        page_number: int | None,
        skip: Iterable[str],
    ) -> list[tuple[Any, str]]:
        """
        Applies the plan to a dictionary and its entries.

        Args:
            obj (DictionaryObject): The dictionary, changed in place.
            path (str): Its location, for error messages.
            page_number (int | None): One-based source page, or None to leave
                field `/Kids` unpruned.
            skip (Iterable[str]): Keys that are not followed.

        Returns:
            list[tuple[Any, str]]: The dictionaries and arrays its kept entries
                refer to, with their locations, in entry order.

        Raises:
            ValueError: If an entry refers to excluded content, or a field to
                prune has a `/Parent` cycle before an entry it inherits.
        """
        if page_number is not None and Kids in obj:
            self.prune_kids(obj, page_number)
        self.check_named_targets(obj, path, page_number)
        self.resolve_destination(obj)
        children = []
        for key, value in [(key, obj.raw_get(key)) for key in obj]:
            if cast("str", key) in skip:
                continue
            entry_path = f"{path}{key}"
            result = self._check(value, entry_path, page_number)
            if result is self._REMOVE:
                del obj[key]
            elif result is not None:
                obj[key] = result
            elif isinstance(
                target := value.get_object(), (DictionaryObject, ArrayObject)
            ):
                children.append((target, entry_path))
        return children

    def _guard_array(
        self, obj: ArrayObject, path: str, page_number: int | None
    ) -> list[tuple[Any, str]]:
        """
        Applies the plan to an array and its items.

        Args:
            obj (ArrayObject): The array, changed in place.
            path (str): Its location, for error messages.
            page_number (int | None): One-based source page, or None to leave
                field `/Kids` unpruned.

        Returns:
            list[tuple[Any, str]]: The dictionaries and arrays its kept items
                refer to, with their locations, in item order.

        Raises:
            ValueError: If an item refers to excluded content.
        """
        children = []
        kept = []
        for index, value in enumerate(obj):
            entry_path = f"{path}[{index}]"
            result = self._check(value, entry_path, page_number)
            if result is self._REMOVE:
                continue
            if result is not None:
                value = result
            elif isinstance(
                target := value.get_object(), (DictionaryObject, ArrayObject)
            ):
                children.append((target, entry_path))
            kept.append(value)
        obj[:] = kept
        return children

    def clone_annotations(self) -> list[list[Any]]:
        """
        Guards and clones the selected annotations of each source page.

        Returns:
            list[list[Any]]: The cloned annotations, one list per source page.

        Raises:
            ValueError: If a selected annotation refers to excluded content,
                or a field to prune has a `/Parent` cycle before an entry it
                inherits.
        """
        for page_number, selected in enumerate(self.annotations, 1):
            for index, annot in selected:
                self.guard(annot.get_object(), f"{Annots}[{index}]", page_number)

        return [
            [annot.clone(self._writer) for _, annot in selected]
            for selected in self.annotations
        ]

    def append_fields(self) -> None:
        """Append a whole input's field roots and calculation order to a merge.

        Ignore null and missing objects and calculation references to fields
        outside the original graph. Reuse the working copies of page widgets
        so the catalog and calculations refer to the same destination fields.

        Raises:
            UnsupportedFeatureError: If a list or live entry has the wrong
                type, or a field refers to an excluded object.
        """
        form = get_entry(self._source.reader.root_object, AcroForm)
        if not isinstance(form, DictionaryObject):
            return
        for key in (Fields, CO):
            copied = self._copy_field_list(form, key)
            if copied:
                root = self._writer.root_object
                destination = root.setdefault(NameObject(AcroForm), DictionaryObject())
                destination.setdefault(NameObject(key), ArrayObject()).extend(copied)

    def _copy_field_list(self, form: DictionaryObject, key: str) -> ArrayObject:
        """
        Guards and clones the fields of a whole input's `/Fields` or `/CO`.

        Args:
            form (DictionaryObject): The input's AcroForm dictionary.
            key (str): `/Fields` or `/CO`.

        Returns:
            ArrayObject: The cloned fields, in order, without null and missing
                objects and, for `/CO`, without fields outside the original
                graph. Empty when the AcroForm has no such list.

        Raises:
            UnsupportedFeatureError: If the list or a live entry has the wrong
                type, or a field refers to an excluded object.
        """
        copied = ArrayObject()
        entries = get_entry(form, key)
        if entries is None:
            return copied
        path = f"{AcroForm}{key}"
        if not isinstance(entries, ArrayObject):
            msg = f"Cannot merge input {self._input_number}: {path} must be an array."
            raise UnsupportedFeatureValueError(msg)
        for index, ref in enumerate(entries):
            field = ref.get_object()
            if field is None or isinstance(field, NullObject):
                continue
            entry = f"{path}[{index}]"
            if (
                not isinstance(field, DictionaryObject)
                or isinstance(field, StreamObject)
                or get_entry(field, Type) not in (None, Annot)
                or (key == CO and not isinstance(ref, IndirectObject))
            ):
                msg = f"Cannot merge input {self._input_number}: {entry} must refer to a field."
                raise UnsupportedFeatureValueError(msg)
            if key == CO and id(field) not in self.full_graph.nodes:
                continue
            copy = self._source.copy(ref)
            self.guard(copy.get_object(), entry, None)
            copied.append(copy.clone(self._writer))
        return copied
