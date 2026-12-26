"""
Find what a source PDF names for a `ClonePlan`: the fields that ResetForm,
SubmitForm and Hide actions name, and the destinations of links and GoTo
actions that name theirs.
"""

from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

from ...backends.pypdf.adapter import get_entry, get_name
from ...core.constants import NAMED_TARGETS
from ...core.pdf_names import S, T
from .selection import PlanSelection, get_destination_key


class NamedTargets(PlanSelection):
    """
    Checks the fields that form actions name and replaces destination names.

    ResetForm, SubmitForm and Hide actions name fields by their fully
    qualified names, which must not name excluded fields. A link's `/Dest` or
    a GoTo action's `/D` that names a destination gets the destination, since
    the writer doesn't have the source's names.
    """

    def _find_field(self, name: str) -> IndirectObject | None:
        """
        Finds a source field by its fully qualified name.

        The field hierarchy under the AcroForm `/Fields` array is indexed on
        first use, including kids that were already pruned.

        Args:
            name (str): The fully qualified field name.

        Returns:
            IndirectObject | None: A reference to the field with that name, or
                None if there is none.
        """
        if self._field_names is None:
            self._field_names = {}
            self._index_field_names(self._field_names)
        return self._field_names.get(name)

    def _index_field_names(self, field_names: dict[str, IndirectObject]) -> None:
        """
        Indexes the source fields by their fully qualified names.

        The first field with a name keeps it. A field stored inline has no
        reference, so it is left out and its kids aren't followed.

        Args:
            field_names (dict[str, IndirectObject]): The index, filled in place
                with references to the working copies of the fields.
        """
        graph = self.full_graph
        stack = [(node, "") for node in graph.roots]
        seen = {node for node, _ in stack}
        while stack:
            node, prefix = stack.pop()
            reference = getattr(node.obj, "indirect_reference", None)
            if reference is None:
                continue
            part = get_entry(node.obj, T)
            if part is not None:
                prefix = f"{prefix}.{part}" if prefix else str(part)
                field_names.setdefault(prefix, self._source.reference(reference))
            for key in node.children:
                child = graph.nodes[key]
                if child not in seen:
                    seen.add(child)
                    stack.append((child, prefix))

    def check_named_targets(
        self, action: DictionaryObject, path: str, page_number: int | None
    ) -> None:
        """
        Rejects an action that names a field that is not cloned.

        ResetForm and SubmitForm actions can name fields in `/Fields`, and Hide
        actions in `/T`, by fully qualified name instead of by reference. Names
        are resolved against the source field hierarchy, including names
        stored as indirect strings, and follow the same rule as references.
        Names of unknown fields are kept.

        Args:
            action (DictionaryObject): A source dictionary, possibly an action.
            path (str): The dictionary's location, for error messages.
            page_number (int | None): Source page, or None for a merge catalog.

        Raises:
            ValueError: If the action names a field that is not cloned.
        """
        kind = get_name(action, S)
        key = NAMED_TARGETS.get(kind) if kind is not None else None
        if key is None or key not in action:
            return

        targets = action[key]
        entries = (
            [(f"{path}{key}[{index}]", target) for index, target in enumerate(targets)]
            if isinstance(targets, ArrayObject)
            else [(f"{path}{key}", targets)]
        )
        for entry_path, target in entries:
            name = target.get_object()
            if isinstance(name, str) and self.is_excluded(self._find_field(name)):
                self.reject(entry_path, page_number)

    def resolve_destination(self, obj: DictionaryObject) -> None:
        """
        Replaces the name of a link's or GoTo action's destination with the destination.

        The writer doesn't have the source's names, so the link's `/Dest` or
        the action's `/D` gets the working copy of the destination that it
        names, whose page reference the guard then maps. A name without a
        destination is kept.

        Args:
            obj (DictionaryObject): A source dictionary, possibly a link or an
                action.
        """
        key = get_destination_key(obj)
        if key is None:
            return
        named = self._destinations.get(self._source.peek(obj.raw_get(key)))
        if named is not None:
            obj[NameObject(key)] = self._source.copy(named)
