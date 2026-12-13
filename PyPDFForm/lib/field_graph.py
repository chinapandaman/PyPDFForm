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
    """A field or widget. Links are identities of resolved objects in this graph."""

    obj: DictionaryObject
    parent: int | None
    children: tuple[int, ...]

    @property
    def short_key(self) -> str | None:
        """The existing short lookup key, including None for unnamed widgets."""
        return get_widget_key(self.obj, False)

    @property
    def full_key(self) -> str:
        """Walk from the original object so a cycle includes each name once."""
        return get_widget_key(self.obj, True)


@dataclass(frozen=True, slots=True)
class WidgetOccurrence:
    """One position in a page's /Annots, even for an unsupported field type."""

    page: int
    annotation_index: int
    widget: FieldNode
    field: FieldNode

    @property
    def rectangle(self) -> tuple:
        """Return the rectangle in PDF coordinates."""
        return tuple(each.get_object() for each in get_array(self.widget.obj, Rect))

    @property
    def appearance(self) -> object:
        """Keep even malformed /AP entries available for inspection."""
        return get_entry(self.widget.obj, AP)

    @property
    def state(self) -> object:
        """The selected appearance state, if present."""
        return get_entry(self.widget.obj, AS)


def _dictionaries(obj: DictionaryObject, key: str) -> tuple[DictionaryObject, ...]:
    """Resolve only dictionary entries, retaining the order and repeated links."""
    return tuple(
        item
        for ref in get_array(obj, key)
        if isinstance(item := ref.get_object(), DictionaryObject)
    )


@dataclass(frozen=True, slots=True, eq=False)
class FieldGraph:
    """A view of a single PDF revision. Treat all borrowed PDF objects as read-only."""

    roots: tuple[FieldNode, ...]
    nodes: Mapping[int, FieldNode]
    widgets: tuple[WidgetOccurrence, ...]
    _acroform: DictionaryObject | None

    @classmethod
    def from_stream(cls, stream: bytes) -> "FieldGraph":
        """Discover fields in the wrapper's stored, decrypted PDF."""
        return cls.discover(PdfReader(BytesIO(stream)) if stream else PdfWriter())

    @classmethod
    def discover(cls, pdf: PdfReader | PdfWriter) -> "FieldGraph":
        """Follow both directions independently, including inconsistent links and cycles."""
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
        """Resolve on demand so a cyclic path cannot prevent structural discovery."""
        return resolve_inherited_entry(
            node.obj, key, self._acroform if key in (DA, Q) else None
        )
