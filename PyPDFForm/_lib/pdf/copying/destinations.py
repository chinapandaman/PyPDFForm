"""
Find the destinations that the names of a source PDF stand for, so a copy keeps
links and GoTo actions that name their destination.
"""

from typing import Any

from pypdf import PdfReader
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    TextStringObject,
)

from ...backends.pypdf.adapter import get_array, get_dictionary
from ...core.pdf_names import D, Dests, Kids, Names


class NamedDestinations:
    """
    Finds the destinations that a PDF's catalog gives names to.

    A link or GoTo action can name its destination instead of giving it.
    ISO 32000-1 looks a name object up in the catalog's `/Dests` dictionary,
    and a string in the `/Dests` name tree of the catalog's `/Names`, whose
    keys are compared byte by byte. pypdf decodes strings, so `(target)` and
    its UTF-16 form `<FEFF0074...>` read as the same text, and the tree is
    looked up by each string's original bytes instead. A name or string that
    its own table has no entry for is looked up in the other by its text, as
    Poppler and pypdf find it. Of entries with the same key, a table keeps the
    first, in the order of the name tree, that is a destination: an array, or
    a dictionary whose `/D` is one. Kids of the name tree that a cycle
    reaches again are skipped.

    The tables are read on the first lookup, so a PDF without names in its
    links isn't read for them. The reader is never changed.
    """

    def __init__(self, reader: PdfReader) -> None:
        """
        Finds the destinations of a PDF, once a name is looked up.

        Args:
            reader (PdfReader): The PDF.
        """
        super().__init__()
        self._reader = reader
        self._tables: tuple[dict[str, Any], dict[bytes, Any], dict[str, Any]] | None = (
            None
        )

    def get(self, name: Any) -> Any:
        """
        Gets the destination that a name or string stands for.

        Args:
            name (Any): A value of the PDF, with references resolved.

        Returns:
            Any: The destination array, or a reference to it, as the PDF has
                it, or None when the value isn't a name or string or names no
                destination.
        """
        if not isinstance(name, (NameObject, TextStringObject, ByteStringObject)):
            return None
        if self._tables is None:
            self._tables = self._read_tables()
        names, strings, texts = self._tables

        if isinstance(name, NameObject):
            text = str(name[1:])
            return names.get(text, texts.get(text))
        found = strings.get(bytes(name.original_bytes))
        if found is None and isinstance(name, TextStringObject):
            found = names.get(str(name))
        return found

    def _read_tables(
        self,
    ) -> tuple[dict[str, Any], dict[bytes, Any], dict[str, Any]]:
        """
        Reads the destinations of the catalog's `/Dests` and of its name tree.

        Returns:
            tuple[dict[str, Any], dict[bytes, Any], dict[str, Any]]: The
                destinations of the `/Dests` dictionary, by name without its
                slash, and of the name tree, by the original bytes of each
                string and by the text of each string that pypdf decodes.
        """
        root = self._reader.root_object
        names = self._read_dests(get_dictionary(root, Dests))
        strings, texts = self._read_name_tree(get_dictionary(root, Names))
        return names, strings, texts

    @staticmethod
    def _read_dests(dests: DictionaryObject | None) -> dict[str, Any]:
        """
        Reads the destinations of the catalog's `/Dests` dictionary.

        Args:
            dests (DictionaryObject | None): The dictionary, or None.

        Returns:
            dict[str, Any]: The destinations, by name without its slash.
        """
        names: dict[str, Any] = {}
        if dests is None:
            return names
        for key in dests:
            destination = NamedDestinations._get_destination(dests.raw_get(key))
            if destination is not None:
                names.setdefault(str(key[1:]), destination)
        return names

    @staticmethod
    def _read_name_tree(
        tree: DictionaryObject | None,
    ) -> tuple[dict[bytes, Any], dict[str, Any]]:
        """
        Reads the destinations of the catalog's name tree.

        Args:
            tree (DictionaryObject | None): The catalog's `/Names`, or None.

        Returns:
            tuple[dict[bytes, Any], dict[str, Any]]: The destinations, by the
                original bytes of each string and by the text of each string
                that pypdf decodes.
        """
        strings: dict[bytes, Any] = {}
        texts: dict[str, Any] = {}
        stack = [tree.raw_get(Dests)] if tree is not None and Dests in tree else []
        seen = set()
        while stack:
            node = stack.pop()
            if isinstance(node, IndirectObject):
                if node.idnum in seen:
                    continue
                seen.add(node.idnum)
            node = node.get_object()
            if not isinstance(node, DictionaryObject):
                continue
            NamedDestinations._read_names(get_array(node, Names), strings, texts)
            stack.extend(reversed(get_array(node, Kids)))
        return strings, texts

    @staticmethod
    def _read_names(
        entries: ArrayObject, strings: dict[bytes, Any], texts: dict[str, Any]
    ) -> None:
        """
        Reads the destinations of one node of the name tree.

        Args:
            entries (ArrayObject): The node's `/Names` array, of keys and values.
            strings (dict[bytes, Any]): The destinations by the original bytes
                of each string, extended in place.
            texts (dict[str, Any]): The destinations by the text of each string
                that pypdf decodes, extended in place.
        """
        for key, value in zip(entries[::2], entries[1::2], strict=False):
            key = key.get_object()
            if not isinstance(key, (TextStringObject, ByteStringObject)):
                continue
            destination = NamedDestinations._get_destination(value)
            if destination is None:
                continue
            strings.setdefault(bytes(key.original_bytes), destination)
            if isinstance(key, TextStringObject):
                texts.setdefault(str(key), destination)

    @staticmethod
    def _get_destination(value: Any) -> Any:
        """
        Gets the destination of an entry of a table.

        Args:
            value (Any): The entry's raw value.

        Returns:
            Any: The array, or the reference to it, when the value is an array
                or a dictionary whose `/D` is one, or else None.
        """
        target = value.get_object()
        if isinstance(target, DictionaryObject) and D in target:
            value = target.raw_get(D)
            target = value.get_object()
        return value if isinstance(target, ArrayObject) else None
