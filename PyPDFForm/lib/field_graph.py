# -*- coding: utf-8 -*-
"""Read-only field discovery for one parsed PDF, independent of middleware."""

from collections.abc import Mapping
from dataclasses import dataclass
from io import BytesIO
from types import MappingProxyType

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject

from .constants import AP, AS, DA, AcroForm, Annots, Fields, Kids, Parent, Q, Rect
from .field_tree import is_widget_annotation
from .patterns import (
    InheritedEntry,
    get_widget_field,
    get_widget_key,
    resolve_inherited_entry,
)
from .utils import get_array, get_dictionary, get_entry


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


@dataclass(frozen=True, slots=True, eq=False)
class FieldGraph:
    """
    A view of a single PDF revision. Treat borrowed PDF objects as read-only.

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
        return cls.discover(PdfReader(BytesIO(stream)) if stream else PdfWriter())

    @classmethod
    def discover(cls, pdf: PdfReader | PdfWriter) -> "FieldGraph":
        """
        Discovers fields from the catalog and page widgets.

        Each dictionary is visited once. Following `/Kids` and `/Parent`
        independently preserves links even when a reverse link is missing.

        Args:
            pdf (PdfReader | PdfWriter): The parsed document.

        Returns:
            FieldGraph: The fields and widget occurrences in this document.
        """
        form = get_dictionary(pdf.root_object, AcroForm)
        roots = _dictionaries(form, Fields) if form is not None else ()
        positions = [
            (number, index, annot)
            for number, page in enumerate(pdf.pages, 1)
            for index, ref in enumerate(get_array(page, Annots))
            if is_widget_annotation(annot := ref.get_object())
        ]
        pending = list(roots)
        pending.extend(annot for _, _, annot in positions)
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
