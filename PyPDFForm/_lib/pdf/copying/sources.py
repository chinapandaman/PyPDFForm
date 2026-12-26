"""
Make working copies of a source PDF's objects, so copying its pages into one
output can change what it copies without changing the source.
"""

from typing import Any, cast

from pypdf import PageObject, PdfReader
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    PdfObject,
    StreamObject,
)

from ...core.pdf_names import Root


class SourceCopies:
    """
    The working copies of a source PDF's objects, for copying them into one output PDF.

    Copying pages changes some of what is copied, such as the page a widget
    points at, or the kids of a field shared with other pages. Those changes
    are made to working copies, so the source reader stays as it was read and
    can be used again, for example to copy its other pages.

    A source object's working copy is made the first time it is asked for, and
    each object number has one. It has the object's own content, with its
    direct parts copied too and its references to other source objects
    pointing at this map. pypdf copies an object into a writer by following its
    references through the PDF that they point at, so copying a working copy
    copies the working copies of the objects it refers to, each once.

    Everything copied from the source into one output, such as its pages,
    annotations, and fonts, must be copied through the same map, so an object
    that several of them use is copied once. Use a new map for each output.

    Attributes:
        reader (PdfReader): The source PDF, which is never changed.
    """

    def __init__(self, reader: PdfReader) -> None:
        """
        Starts a map without working copies.

        Args:
            reader (PdfReader): The source PDF.
        """
        super().__init__()
        self.reader = reader
        self._copies: dict[int, PdfObject | None] = {}

    @property
    def root_object(self) -> DictionaryObject:
        """
        Gets the working copy of the source's catalog, as pypdf's PDFs have it.

        Returns:
            DictionaryObject: The working copy of the catalog.
        """
        return cast(
            "DictionaryObject", self.get_object(self.reader.trailer.raw_get(Root))
        )

    def reference(self, reference: IndirectObject) -> IndirectObject:
        """
        Gets the reference to the working copy of a source object.

        Args:
            reference (IndirectObject): A reference to the source object.

        Returns:
            IndirectObject: A reference with the same number that points at
                this map.
        """
        return IndirectObject(reference.idnum, reference.generation, self)

    def get_object(self, reference: IndirectObject) -> PdfObject | None:
        """
        Gets the working copy of a source object, making it on first use.

        pypdf calls this to follow a reference that points at this map.

        Args:
            reference (IndirectObject): A reference to the object.

        Returns:
            PdfObject | None: The working copy, or None when the source
                has no such object.
        """
        if reference.idnum not in self._copies:
            original = self.reader.get_object(
                IndirectObject(reference.idnum, reference.generation, self.reader)
            )
            self._copies[reference.idnum] = (
                self.copy(original, self.reference(reference))
                if original is not None
                else None
            )
        return self._copies[reference.idnum]

    def peek(self, value: Any) -> Any:
        """
        Reads a source value without making a working copy.

        Use it to look through many objects, such as the whole field tree,
        without copying them. Don't change what it returns.

        Args:
            value (Any): A value of a source object or of a working copy.

        Returns:
            Any: For a reference to a source object, its working copy if it
                has one, or else the source object. Other values as they are.
        """
        if isinstance(value, IndirectObject) and (
            value.pdf is self or value.pdf is self.reader
        ):
            if value.idnum in self._copies:
                return self._copies[value.idnum]
            return self.reader.get_object(
                IndirectObject(value.idnum, value.generation, self.reader)
            )
        return value

    def peek_entry(self, obj: DictionaryObject, key: str, default: Any = None) -> Any:
        """
        Reads an entry of a dictionary without making a working copy, as `peek` does.

        Args:
            obj (DictionaryObject): A source dictionary or a working copy.
            key (str): The entry's key.
            default (Any): The value when the dictionary has no such entry.
                Defaults to None.

        Returns:
            Any: The entry's value, read with `peek`, or `default`.
        """
        return self.peek(obj.raw_get(key)) if key in obj else default

    def copy_page(self, index: int) -> PageObject:
        """
        Makes a working copy of a source page, with the entries it inherits.

        The copy isn't kept in the map: references to the page aren't followed
        when pages are copied, but pointed at the output page.

        Args:
            index (int): The page's 0-based index.

        Returns:
            PageObject: The copy, whose reference points at this map.
        """
        page = self.reader.pages[index]
        return cast(
            "PageObject",
            self.copy(
                page, self.reference(cast("IndirectObject", page.indirect_reference))
            ),
        )

    def copy(self, value: Any, reference: IndirectObject | None = None) -> Any:
        """
        Copies a source value, pointing its references at this map.

        A dictionary, including a stream or a page, and an array are copied
        with their direct parts. Their other attributes, such as a stream's
        data or a page's PDF, are kept, so pypdf copies them as it copies the
        source, except a stream's decoded data that pypdf may have cached:
        pypdf writes a stream's stored data, and decodes the copy's again if
        it is read. Other values can't be changed, so they are kept as they
        are.

        Args:
            value (Any): The source value.
            reference (IndirectObject | None): The reference of the copy,
                for a source object. Defaults to None, for a direct value.

        Returns:
            Any: A reference that points at this map for a reference, a copy
                for a dictionary or array, and other values as they are.
        """
        if isinstance(value, IndirectObject):
            return self.reference(value) if value.pdf is self.reader else value
        if isinstance(value, DictionaryObject):
            dictionary = type(value).__new__(type(value))
            self._copy_attributes(value, dictionary, reference)
            if isinstance(dictionary, StreamObject):
                dictionary.decoded_self = None
            for key in value:
                dict.__setitem__(dictionary, key, self.copy(value.raw_get(key)))
            return dictionary
        if isinstance(value, ArrayObject):
            array = type(value).__new__(type(value))
            self._copy_attributes(value, array, reference)
            list.extend(array, (self.copy(each) for each in value))
            return array
        return value

    def _copy_attributes(
        self, value: PdfObject, result: PdfObject, reference: IndirectObject | None
    ) -> None:
        """Keep backend attributes but point the copy's reference at this map."""
        result.__dict__.update(vars(value))
        if "indirect_reference" in vars(value):
            result.indirect_reference = (
                reference
                if reference is not None
                else self.copy(value.indirect_reference)
            )
