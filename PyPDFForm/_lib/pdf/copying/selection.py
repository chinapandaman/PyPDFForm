"""
Choose what a `ClonePlan` copies of one source PDF: the annotations of the
selected pages, the fields their widgets need, and which references point at
excluded content.
"""

from collections.abc import Callable
from functools import cached_property
from typing import Any, NoReturn, cast

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

from ...backends.pypdf.adapter import get_entry, get_name
from ...core.errors import UnsupportedFeatureValueError
from ...core.pdf_names import (
    A,
    AcroForm,
    Annots,
    D,
    Dest,
    GoTo,
    Kids,
    Link,
    P,
    Parent,
    Root,
    S,
    Subtype,
)
from ..fields.graph import FieldGraph
from .destinations import NamedDestinations
from .sources import SourceCopies


class PlanSelection:
    """
    Holds the state of a `ClonePlan` and chooses what it copies.

    It records the source's working copies, the writer, the selected pages and
    their annotations, and the fields those annotations need, and decides
    which references point at excluded content. `NamedTargets`, `KidsPruning`
    and `ClonePlan` build on this state.
    """

    def __init__(
        self,
        source: SourceCopies,
        writer: PdfWriter,
        page_references: dict[int, IndirectObject],
        select: Callable[[DictionaryObject], bool] | None = None,
        get_full_name: Callable[[DictionaryObject], str] | None = None,
        *,
        input_number: int | None = None,
        destinations: NamedDestinations | None = None,
    ) -> None:
        """
        Plan the transfer of one source PDF into a writer.

        Args:
            source (SourceCopies): The working copies of the source PDF, for
                this writer.
            writer (PdfWriter): The writer the annotations are cloned into.
            page_references (dict[int, IndirectObject]): The references that
                replace each selected page, keyed by the object numbers of the
                source pages. Other pages are excluded.
            select (Callable[[DictionaryObject], bool] | None): Decides which
                annotations of selected pages are cloned. Defaults to all.
            get_full_name (Callable[[DictionaryObject], str] | None): Gives
                the full name of a source field with a name, for a
                `ParentCycleError`'s `full_name_message`. It is called only
                when that error is raised. Defaults to None.
            input_number (int | None): One-based position in a merge, including
                empty inputs. Defaults to None for other operations.
            destinations (NamedDestinations | None): The named
                destinations of the source PDF, to share their lookup between
                the plans of one reader. Defaults to a new lookup.
        """
        super().__init__()
        reader = source.reader
        self._input_number = input_number
        self._source = source
        self._destinations = (
            destinations if destinations is not None else NamedDestinations(reader)
        )
        self._writer = writer
        self._get_full_name = get_full_name
        self._pages = set(page_references)
        self._references = dict(page_references)
        self._visited: dict[int, Any] = {}

        forbidden = set()
        root = reader.trailer.raw_get(Root)
        self._references[root.idnum] = cast(
            "IndirectObject", writer.root_object.indirect_reference
        )
        acroform = root.get_object().get(AcroForm)
        if isinstance(acroform, IndirectObject):
            forbidden.add(acroform.idnum)

        self._excluded_pages: set[int] = set()
        for page in reader.pages:
            page_id = cast("IndirectObject", page.indirect_reference).idnum
            if page_id not in self._pages:
                self._excluded_pages.add(page_id)
            forbidden.update(_get_ancestors(page))
        forbidden |= self._excluded_pages

        self.annotations: list[list[tuple[int, Any]]] = []
        self._dropped = self._select_annotations(select)
        self._kept_fields = self._selected_ancestors()
        self._excluded_fields: dict[int, bool] = {}
        self._field_names: dict[str, IndirectObject] | None = None
        self._forbidden = (forbidden | self._dropped) - set(self._references)

    def _select_annotations(
        self, select: Callable[[DictionaryObject], bool] | None
    ) -> set[int]:
        """Collect annotations by page and return the IDs of dropped annotations."""
        kept = set()
        dropped = set()
        owned = set()
        for page in self._source.reader.pages:
            reference = cast("IndirectObject", page.indirect_reference)
            selected = []
            annots = page.get(Annots, ArrayObject()).get_object()
            if reference.idnum not in self._pages:
                dropped.update(
                    annot.idnum for annot in annots if isinstance(annot, IndirectObject)
                )
                self.annotations.append(selected)
                continue
            for index, annot in enumerate(annots):
                annot, obj, keep = self._copy_annotation(annot, select, kept, dropped)
                if not keep:
                    continue
                selected.append((index, annot))
                if P in obj and id(obj) not in owned:
                    obj[NameObject(P)] = self._source.reference(reference)
                owned.add(id(obj))
            self.annotations.append(selected)

        return dropped - kept

    def _copy_annotation(
        self,
        annot: Any,
        select: Callable[[DictionaryObject], bool] | None,
        kept: set[int],
        dropped: set[int],
    ) -> tuple[Any, Any, bool]:
        """
        Copies an annotation of a selected page and records whether it is kept.

        Args:
            annot (Any): The entry of the page's `/Annots` array.
            select (Callable[[DictionaryObject], bool] | None): Decides which
                annotations are cloned, or None for all.
            kept (set[int]): The object numbers of kept annotations, extended
                in place.
            dropped (set[int]): The object numbers of dropped annotations,
                extended in place.

        Returns:
            tuple[Any, Any, bool]: The working copy of the entry, its resolved
                object, and whether the annotation is kept.
        """
        annot = self._source.copy(annot)
        obj = annot.get_object()
        keep = self._is_selected(obj, select)
        if isinstance(annot, IndirectObject):
            (kept if keep else dropped).add(annot.idnum)
        return annot, obj, keep

    def _source_graph(
        self, selection: dict[int, list[int]] | None = None
    ) -> FieldGraph:
        """Read source links before any working copies are pruned."""
        return FieldGraph.discover(self._source.reader, selection=selection)

    @cached_property
    def full_graph(self) -> FieldGraph:
        """Share the original field graph between named actions and calculation order."""
        return self._source_graph()

    def _selected_ancestors(self) -> set[int]:
        """Find source fields needed by selected widgets before pruning any copies."""
        graph = self._source_graph(
            {
                page: [index for index, _ in annotations]
                for page, annotations in enumerate(self.annotations, 1)
                if annotations
            }
        )
        result = set()
        for occurrence in graph.widgets:
            parent = occurrence.widget.parent
            if parent is None:
                continue
            for node in graph.lineage(graph.nodes[parent]):
                reference = getattr(node.obj, "indirect_reference", None)
                if reference is None or reference.idnum in result:
                    break
                result.add(reference.idnum)
        return result

    def get_destination_page(self, destination: Any) -> int | None:
        """
        Gets the object number of the page a destination refers to.

        Args:
            destination (Any): An explicit destination, a name or string that
                names one, or a reference to either.

        Returns:
            int | None: The object number of the destination's first element when
                it is an indirect reference, or None for names without a
                destination and other values.
        """
        if isinstance(destination, IndirectObject):
            destination = destination.get_object()
        named = self._destinations.get(destination)
        if named is not None:
            destination = named.get_object()
        if (
            isinstance(destination, ArrayObject)
            and destination
            and isinstance(destination[0], IndirectObject)
        ):
            return destination[0].idnum
        return None

    def _is_selected(
        self,
        annot: DictionaryObject,
        select: Callable[[DictionaryObject], bool] | None,
    ) -> bool:
        """
        Checks whether an annotation of a selected page is cloned.

        Args:
            annot (DictionaryObject): The annotation dictionary.
            select (Callable[[DictionaryObject], bool] | None): The
                annotation filter, if any.

        Returns:
            bool: False if `select` rejects the annotation or it is a link whose
                destination, explicit or named, is not a selected page,
                otherwise True.
        """
        target = self.get_destination_page(_get_link_destination(annot))
        return (select is None or select(annot)) and (
            target is None or target in self._pages
        )

    def _is_excluded_field(self, reference: IndirectObject) -> bool:
        """
        Checks whether a reference is a field whose widgets are all not cloned.

        A field is excluded when its `/Kids` subtree contains an annotation that
        is not cloned and the field is not an ancestor of a cloned widget.
        Fields without widgets on any page are not excluded. Results are cached.

        Args:
            reference (IndirectObject): A reference to a source object.

        Returns:
            bool: True if the referenced object is an excluded field.
        """
        if reference.idnum in self._kept_fields:
            return False
        if reference.idnum not in self._excluded_fields:
            result = False
            stack = [reference]
            seen = {reference.idnum}
            while stack and not result:
                node = stack.pop()
                result = node.idnum in self._dropped
                obj = self._source.peek(node)
                if isinstance(obj, DictionaryObject):
                    kids = [
                        kid
                        for kid in self._source.peek_entry(obj, Kids, ArrayObject())
                        if isinstance(kid, IndirectObject) and kid.idnum not in seen
                    ]
                    seen.update(kid.idnum for kid in kids)
                    stack.extend(kids)
            self._excluded_fields[reference.idnum] = result
        return self._excluded_fields[reference.idnum]

    def is_excluded(self, value: Any) -> bool:
        """
        Checks whether a value refers to content that is not cloned.

        Args:
            value (Any): A raw value from a source object, or None.

        Returns:
            bool: True if the value is a source reference to an excluded page,
                the page tree, the AcroForm dictionary, an annotation that is
                not cloned, or a field whose widgets are all not cloned.
        """
        return (
            isinstance(value, IndirectObject)
            and value.pdf is self._source
            and value.idnum not in self._references
            and (value.idnum in self._forbidden or self._is_excluded_field(value))
        )

    def reject(self, path: str, page_number: int | None) -> NoReturn:
        """Identify the input and, for page content, the source page."""
        if self._input_number is not None:
            location = f"Cannot merge input {self._input_number}"
            if page_number is not None:
                location += f", page {page_number}"
            msg = (
                f"{location}: {path} refers to content outside the copy, "
                "such as the source page tree or AcroForm."
            )
        else:
            msg = (
                f"Cannot copy page {page_number}: {path} refers to content that is "
                "not being copied, such as another page or a field or annotation on "
                "one."
            )
        raise UnsupportedFeatureValueError(msg)


def get_destination_key(obj: DictionaryObject) -> str | None:
    """
    Gets the key of the destination of a link or GoTo action.

    Replacing destination names uses it for links and actions. Selecting
    links and removing GoTo actions use it to recognize a GoTo action, so
    all three agree on which actions have destinations. A `/Subtype` or
    `/S` is read through a reference.

    Args:
        obj (DictionaryObject): A source dictionary, possibly a link or an
            action.

    Returns:
        str | None: `/Dest` for a link with one, `/D` for a GoTo action with
            one, or None for other dictionaries.
    """
    if get_entry(obj, Subtype) == Link and Dest in obj:
        return Dest
    if get_name(obj, S) == GoTo and D in obj:
        return D
    return None


def _get_link_destination(annot: DictionaryObject) -> Any:
    """
    Gets the destination of a link annotation.

    Args:
        annot (DictionaryObject): The annotation dictionary.

    Returns:
        Any: The link's `/Dest`, or the `/D` of its GoTo action, or None for
            other annotations and actions.
    """
    if get_entry(annot, Subtype) != Link:
        return None
    if Dest in annot:
        return annot.raw_get(Dest)

    action = get_entry(annot, A)
    if isinstance(action, DictionaryObject) and get_destination_key(action) == D:
        return action.raw_get(D)
    return None


def _get_ancestors(obj: DictionaryObject) -> set[int]:
    """
    Collects the object numbers along the `/Parent` chain of an object.

    Args:
        obj (DictionaryObject): A page or page tree node.

    Returns:
        set[int]: The object numbers of its ancestors.
    """
    result = set()
    parent = obj.get(Parent)
    while isinstance(parent, IndirectObject) and parent.idnum not in result:
        result.add(parent.idnum)
        node = parent.get_object()
        parent = node.get(Parent) if isinstance(node, DictionaryObject) else None
    return result
