"""
Resolve the entries that a field inherits from its ancestors and the AcroForm,
such as its value, flags and default appearance.
"""

from typing import Any, NamedTuple

from pypdf.generic import DictionaryObject

from ...backends.pypdf.adapter import get_dictionary, get_entry
from ...core.errors import UnsupportedFeatureValueError
from ...core.pdf_names import Parent, Subtype, Widget
from ..objects import has_name
from .keys import get_widget_field


class InheritedEntry(NamedTuple):
    """
    An inheritable field entry resolved for a widget.

    Attributes:
        value (Any): The resolved value, or None when nothing sets the entry.
        target (DictionaryObject): Where a changed value for the widget is
            written: the widget when the value is its own, and otherwise the
            field the widget belongs to, as `get_widget_field` describes, so
            that the fields above it, which other fields can share, and the
            AcroForm default are never changed.
        source (DictionaryObject | None): The dictionary supplying the value,
            or None if the entry was absent throughout.
    """

    value: Any
    target: DictionaryObject
    source: DictionaryObject | None


def resolve_inherited_entry(
    widget: DictionaryObject, key: str, acroform: DictionaryObject | None
) -> InheritedEntry:
    """
    Resolves an inheritable field entry, such as `/DA`, for a widget.

    The entry is looked up on the widget, then on each field along its
    `/Parent` chain, then in the AcroForm, whose entry is the document's
    default. A value of its own on the widget or a lower field takes
    precedence over the ones above it. A null entry is treated as absent, as
    ISO 32000-1 specifies, so the lookup continues past it. A `/Parent`
    already reached is a cycle, and raises. Otherwise, the chain ends before
    the `/Parent` of a dictionary with a name when that parent is a widget
    annotation: it can't be a field above it, but is a field of its own,
    such as a checkbox whose widget is merged with it, so the two don't share
    entries. A widget without a name still belongs to its parent, as
    `get_widget_field` describes. Not every entry is inherited, or has an
    AcroForm default, so callers choose the entries they resolve.

    Args:
        widget (DictionaryObject): The widget annotation.
        key (str): The entry to resolve, such as `/DA`.
        acroform (DictionaryObject | None): The AcroForm dictionary, or
            None for an entry without a document default.

    Returns:
        InheritedEntry: The resolved value and where to write a changed value.

    Raises:
        ValueError: If the `/Parent` chain has a cycle before the entry is
            found.
    """
    own_field = get_widget_field(widget)
    seen = {id(widget)}
    node = widget
    while True:
        value = get_entry(node, key)
        if value is not None:
            return InheritedEntry(value, widget if node is widget else own_field, node)

        parent = get_dictionary(node, Parent)
        if parent is None:
            break
        if id(parent) in seen:
            msg = f"Cannot resolve {key}: the /Parent chain of the field has a cycle."
            raise UnsupportedFeatureValueError(msg)
        if has_name(node) and get_entry(parent, Subtype) == Widget:
            break
        seen.add(id(parent))
        node = parent

    value = get_entry(acroform, key) if acroform is not None else None
    return InheritedEntry(value, own_field, acroform if value is not None else None)


def get_inherited_value(widget: DictionaryObject, key: str) -> Any:
    """
    Reads an inheritable entry of a widget without an AcroForm default.

    A `/Parent` cycle reached before the entry is found reads as no entry, so
    a PDF with one can still be opened; changing such an entry raises instead.

    Args:
        widget (DictionaryObject): The widget annotation.
        key (str): The entry to read, such as `/Ff`.

    Returns:
        Any: The resolved value, or None when nothing sets the entry.
    """
    try:
        return resolve_inherited_entry(widget, key, None).value
    except ValueError:
        return None


class InheritedValues:
    """
    Reads one inheritable entry of many fields, each field above them once.

    Each read gives what `get_inherited_value` gives, following the same
    `/Parent` chain: it ends at a dictionary with the entry, at one without
    a `/Parent`, before a `/Parent` already reached, which is a cycle, and
    before the `/Parent` of a dictionary with a name when that parent is a
    widget annotation. Every dictionary on the way gets the value found,
    or None, so a scan of a form, whose fields share the fields above
    them, reads each of those once. A dictionary is known by identity, and
    kept, so the PDF must not change while it is used.
    """

    def __init__(self, key: str) -> None:
        """
        Starts with no dictionary read.

        Args:
            key (str): The entry to read, such as `/FT`.
        """
        super().__init__()
        self.key = key
        self._found: dict[int, tuple[DictionaryObject, Any]] = {}

    def get(self, widget: DictionaryObject) -> Any:
        """
        Reads the entry of a field or widget, its own or inherited.

        A chain that reaches a dictionary already read stops there, since
        what that dictionary gives is what the rest of the chain gives. A
        cycle gives None to every dictionary on the way, since none of them
        has the entry, as `get_inherited_value` reads a cycle.

        Args:
            widget (DictionaryObject): The field or widget.

        Returns:
            Any: The resolved value, or None when nothing sets the entry.
        """
        path: list[DictionaryObject] = []
        on_path: set[int] = set()
        node = widget
        value = None
        while (known := self._found.get(id(node))) is None:
            path.append(node)
            on_path.add(id(node))
            value = get_entry(node, self.key)
            if value is not None:
                break
            parent = get_dictionary(node, Parent)
            if (
                parent is None
                or id(parent) in on_path
                or (has_name(node) and get_entry(parent, Subtype) == Widget)
            ):
                break
            node = parent
        else:
            value = known[1]

        for each in path:
            self._found[id(each)] = (each, value)
        return value
