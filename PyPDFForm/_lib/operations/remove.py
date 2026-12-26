"""
Remove form fields by key from page annotations, the field tree, the
calculation order and the form actions that name them, and list the keys that
removal can match.
"""

from collections.abc import Iterator

from pypdf.generic import ArrayObject, DictionaryObject, NameObject

from ..backends.pypdf.adapter import (
    edit_pdf,
    get_array,
    get_dictionary,
    read_pdf,
    write_pdf,
)
from ..core.errors import UnsupportedFeatureValueError, field_label, naming_field
from ..core.pdf_names import CO, AcroForm, Annots, Fields
from ..pdf.fields.actions import find_actions, remove_action_targets
from ..pdf.fields.detach import detach_field, is_detached
from ..pdf.fields.graph import FieldGraph
from ..pdf.fields.keys import get_widget_key
from ..pdf.fields.names import get_field_names
from ..pdf.objects import has_name


def remove_widgets_by_keys(
    pdf: bytes, keys: list[str], use_full_widget_name: bool = False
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
    them, as described in `remove_action_targets`; JavaScript is not changed.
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
        keys (list[str]): A list of field keys to remove.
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

    writer = edit_pdf(pdf)
    acroform = get_dictionary(writer.root_object, AcroForm) or DictionaryObject()
    graph = FieldGraph.discover(writer)
    names = get_field_names(graph)
    actions = find_actions(writer.root_object)

    top_matches, removed = _removal_targets(graph, set(keys), use_full_widget_name)
    for page in writer.pages:
        annots = get_array(page, Annots)
        kept = ArrayObject(ref for ref in annots if id(ref.get_object()) not in removed)
        if len(kept) != len(annots):
            page[NameObject(Annots)] = kept

    detached = {}
    for field in top_matches:
        detached.update((id(each), each) for each in detach_field(writer, field))

    # Some producers also list descendants as independent catalog roots.
    roots = get_array(acroform, Fields)
    roots[:] = [ref for ref in roots if id(ref.get_object()) not in removed]

    calculation_order = get_array(acroform, CO)
    if calculation_order:
        calculation_order[:] = [
            reference
            for reference in calculation_order
            if not is_detached(reference.get_object(), detached)
        ]
        if not calculation_order:
            del acroform[CO]

    remove_action_targets(
        actions, detached, names - get_field_names(FieldGraph.discover(writer))
    )

    if detached:
        # detached objects are still in the writer, and cloning the written
        # PDF copies only the objects reachable from its trailer
        writer = edit_pdf(write_pdf(writer))

    return write_pdf(writer)


def _removal_targets(
    graph: FieldGraph, key_set: set[str], use_full_widget_name: bool
) -> tuple[list[DictionaryObject], set[int]]:
    """Find the fields to detach and the identities of all their descendants."""
    # Resolve every direct match before checking descendants. A child can
    # precede its parent in /Annots, even on an earlier page.
    matched = {
        id(field): field
        for field in _removal_candidates(graph)
        if get_widget_key(field, use_full_widget_name) in key_set
    }
    # Validate the original links before editing either the catalog or pages.
    # A chain ending on a node with a parent stopped at a cycle.
    top_matches = []
    for field in matched.values():
        chain = list(graph.lineage(graph.nodes[id(field)]))
        if chain[-1].parent is not None:
            with naming_field(field_label(get_widget_key(field, use_full_widget_name))):
                msg = "Cannot remove the field: the /Parent chain of the field has a cycle."
                raise UnsupportedFeatureValueError(msg)
        if not any(id(parent.obj) in matched for parent in chain[1:]):
            top_matches.append(field)

    removed = {
        key
        for key, node in graph.nodes.items()
        if any(id(ancestor.obj) in matched for ancestor in graph.lineage(node))
    }
    return top_matches, removed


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
    reader = read_pdf(pdf)
    return {
        get_widget_key(each, use_full_widget_name)
        for each in _removal_candidates(FieldGraph.discover(reader))
    }


def _removal_candidates(graph: FieldGraph) -> Iterator[DictionaryObject]:
    """Yield terminal catalog fields followed by every page widget."""
    stack = list(reversed(graph.roots))
    seen = set()
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        children = [graph.nodes[key] for key in node.children]
        if any(has_name(child.obj) for child in children):
            stack.extend(reversed(children))
        else:
            yield node.obj
    for occurrence in graph.widgets:
        yield occurrence.widget.obj
