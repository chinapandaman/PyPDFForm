"""Read-only field discovery for one parsed PDF, independent of middleware."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TypeGuard

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject

from ...backends.pypdf.adapter import (
    get_array,
    get_dictionary,
    get_entry,
    new_pdf,
    read_pdf,
)
from ...core.pdf_names import (
    AP,
    AS,
    DA,
    AcroForm,
    Annots,
    Fields,
    Kids,
    Parent,
    Q,
    Rect,
    Subtype,
    Widget,
)
from .patterns import (
    InheritedEntry,
    get_widget_field,
    get_widget_key,
    resolve_inherited_entry,
)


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


@dataclass(frozen=True, slots=True, eq=False)
class FieldNode:
    """
    A field or widget in one parsed PDF.

    Attributes:
        obj (DictionaryObject): The original dictionary, kept for its identity.
        parent (int | None): The key of the parent in `FieldGraph.nodes`,
            or None when `/Parent` does not resolve to a dictionary.
        children (tuple[int, ...]): Keys of the dictionaries in `/Kids`,
            in their original order.
    """

    obj: DictionaryObject
    parent: int | None
    children: tuple[int, ...]

    @property
    def short_key(self) -> str | None:
        """
        Gets the short lookup key.

        Returns:
            str | None: The node's name or its parent's name, or None when
                neither has a name.
        """
        return get_widget_key(self.obj, False)

    @property
    def full_key(self) -> str:
        """
        Gets the full key from the original dictionary so a parent cycle
        includes each field only once.

        Returns:
            str: The key computed by `get_widget_key` with full names enabled.
        """
        return get_widget_key(self.obj, True)


@dataclass(frozen=True, slots=True)
class WidgetOccurrence:
    """
    One entry in a page's `/Annots` array, including unsupported widgets.

    Attributes:
        page (int): The one-based page number.
        annotation_index (int): The zero-based index among all annotations.
        widget (FieldNode): The annotation that supplies the appearance.
        field (FieldNode): The field this widget belongs to, which can be
            the widget itself.
    """

    page: int
    annotation_index: int
    widget: FieldNode
    field: FieldNode

    @property
    def rectangle(self) -> tuple:
        """
        Gets the widget's rectangle in PDF coordinates.

        Returns:
            tuple: The resolved entries of `/Rect`, or an empty tuple if
                `/Rect` is missing or isn't an array. The array length and
                entry types are unchecked.
        """
        return tuple(each.get_object() for each in get_array(self.widget.obj, Rect))

    @property
    def appearance(self) -> object:
        """
        Reads the appearance without repairing malformed entries.

        Returns:
            object: The resolved `/AP` entry, or None if missing or null.
        """
        return get_entry(self.widget.obj, AP)

    @property
    def state(self) -> object:
        """
        Gets the widget's selected appearance state.

        Returns:
            object: The resolved `/AS` entry, or None if missing or null.
        """
        return get_entry(self.widget.obj, AS)


def _dictionaries(obj: DictionaryObject, key: str) -> tuple[DictionaryObject, ...]:
    """
    Gets the dictionaries in an array entry.

    Args:
        obj (DictionaryObject): The dictionary containing the array.
        key (str): The array key, such as `/Kids`.

    Returns:
        tuple[DictionaryObject, ...]: The resolved dictionaries in array
            order, including repeated references.
    """
    return tuple(
        item
        for ref in get_array(obj, key)
        if isinstance(item := ref.get_object(), DictionaryObject)
    )


def _find_widgets(
    pdf: PdfReader | PdfWriter, selection: Mapping[int, list[int]] | None
) -> list[tuple[int, int, DictionaryObject]]:
    """
    Finds the widget annotations of a document's pages.

    Args:
        pdf (PdfReader | PdfWriter): The parsed document.
        selection (Mapping[int, list[int]] | None): The annotation indices to
            look at by one-based page, or None for every annotation.

    Returns:
        list[tuple[int, int, DictionaryObject]]: The one-based page number,
            the index in the page's `/Annots` and the dictionary of each
            widget, in page order.
    """
    positions = []
    for number, page in enumerate(pdf.pages, 1):
        if selection is not None and number not in selection:
            continue
        annotations = get_array(page, Annots)
        indices = range(len(annotations)) if selection is None else selection[number]
        for index in indices:
            annot = annotations[index].get_object()
            if is_widget_annotation(annot):
                positions.append((number, index, annot))
    return positions


def _discover_nodes(pending: list[DictionaryObject]) -> dict[int, FieldNode]:
    """
    Visits the dictionaries that `/Kids` and `/Parent` reach from some starts.

    Args:
        pending (list[DictionaryObject]): The dictionaries to start from,
            visited from the last one. The list is used up.

    Returns:
        dict[int, FieldNode]: A node for each dictionary, keyed by its `id`.
    """
    nodes = {}
    while pending:
        obj = pending.pop()
        if id(obj) in nodes:
            continue
        parent = get_dictionary(obj, Parent)
        children = _dictionaries(obj, Kids)
        nodes[id(obj)] = FieldNode(
            obj,
            id(parent) if parent is not None else None,
            tuple(map(id, children)),
        )
        pending.extend(children)
        if parent is not None:
            pending.append(parent)
    return nodes


@dataclass(frozen=True, slots=True, eq=False)
class FieldGraph:
    """
    A snapshot of links in one PDF revision. Reader objects are read-only.
    Writer objects may be edited, but structural edits invalidate the links.

    Attributes:
        roots (tuple[FieldNode, ...]): Fields listed in the catalog.
        nodes (Mapping[int, FieldNode]): Nodes indexed by the identity of
            each resolved dictionary within this graph.
        widgets (tuple[WidgetOccurrence, ...]): Widget occurrences in page
            and annotation order.
        acroform (DictionaryObject | None): The form supplying document defaults.
    """

    roots: tuple[FieldNode, ...]
    nodes: Mapping[int, FieldNode]
    widgets: tuple[WidgetOccurrence, ...]
    acroform: DictionaryObject | None

    @classmethod
    def from_stream(cls, stream: bytes) -> "FieldGraph":
        """
        Discovers fields in a wrapper's stored PDF.

        Args:
            stream (bytes): The decrypted PDF, or empty bytes for an empty wrapper.

        Returns:
            FieldGraph: The graph of the stored revision.
        """
        return cls.discover(read_pdf(stream) if stream else new_pdf())

    @classmethod
    def discover(
        cls,
        pdf: PdfReader | PdfWriter,
        *,
        selection: Mapping[int, list[int]] | None = None,
    ) -> "FieldGraph":
        """
        Discovers fields from the catalog and page widgets.

        Each dictionary is visited once. Following `/Kids` and `/Parent`
        independently preserves links even when a reverse link is missing.

        Args:
            pdf (PdfReader | PdfWriter): The parsed document.
            selection (Mapping[int, list[int]] | None): For copying annotations,
                start only at these annotation indices by one-based page.
                By default start at every widget and all catalog roots.

        Returns:
            FieldGraph: The fields and widget occurrences in this document.
        """
        form = get_dictionary(pdf.root_object, AcroForm)
        roots = (
            _dictionaries(form, Fields)
            if form is not None and selection is None
            else ()
        )
        positions = _find_widgets(pdf, selection)
        nodes = _discover_nodes([*roots, *(annot for _, _, annot in positions)])
        return cls(
            tuple(nodes[id(root)] for root in roots),
            MappingProxyType(nodes),
            tuple(
                WidgetOccurrence(
                    page, index, nodes[id(obj)], nodes[id(get_widget_field(obj))]
                )
                for page, index, obj in positions
            ),
            form,
        )

    def lineage(self, node: FieldNode) -> Iterator[FieldNode]:
        """Yield a node and its parents, stopping before the first repeated node."""
        seen = set()
        while node not in seen:
            yield node
            if node.parent is None:
                return
            seen.add(node)
            node = self.nodes[node.parent]

    def last_in_lineage(self, node: FieldNode) -> FieldNode:
        """Return the root, or the last distinct node before a parent repeats.

        In a cycle the returned node's parent identifies the first repeated node.
        """
        if node.parent is None:
            return node
        last = node
        for ancestor in self.lineage(node):
            last = ancestor
        return last

    def inherited(self, node: FieldNode, key: str) -> InheritedEntry:
        """
        Resolves an inherited entry on demand so a cycle cannot prevent discovery.

        The AcroForm supplies defaults for `/DA` and `/Q`. Inspection and
        edits ignore `/Q` when its source is the AcroForm.

        Args:
            node (FieldNode): The node in this graph to start from.
            key (str): The inheritable entry to resolve.

        Returns:
            InheritedEntry: The value, edit target and source dictionary.

        Raises:
            ValueError: If the parent chain cycles before the entry is found.
        """
        return resolve_inherited_entry(
            node.obj, key, self.acroform if key in (DA, Q) else None
        )
