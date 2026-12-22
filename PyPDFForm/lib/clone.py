# -*- coding: utf-8 -*-
"""
Copy pages, annotations and form catalogs into a destination PDF.

A `ClonePlan` maps source page and catalog references to the writer. A merge
also transfers field roots and calculation references through the same
`SourceCopies` as pages and resources. Extraction and field creation select
only the annotations needed in the destination. All edits happen on working
copies so one reader can supply independent outputs.
"""

from collections.abc import Callable
from functools import cached_property
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, NoReturn, Optional, cast

from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    PdfObject,
    StreamObject,
    TextStringObject,
)

from .constants import (
    AP,
    AS,
    CO,
    DV,
    FT,
    NAMED_TARGETS,
    A,
    AcroForm,
    Annot,
    Annots,
    Btn,
    D,
    Dest,
    Dests,
    Fields,
    GoTo,
    Kids,
    Link,
    N,
    Names,
    Off,
    Opt,
    P,
    Parent,
    R,
    Root,
    S,
    Subtype,
    T,
    Type,
    V,
    Widget,
)
from .errors import UnsupportedFeatureValueError, field_label, name_field
from .pypdf_adapter import get_array, get_dictionary, get_entry, get_name

if TYPE_CHECKING:
    from .field_graph import FieldGraph


class ParentCycleError(UnsupportedFeatureValueError):
    """
    A `/Parent` chain with a cycle, reached while copying a page.

    It is an `UnsupportedFeatureError` and also a `ValueError`. Its message
    names a field with a name by its name, its key without full names.
    `full_name_message` names the field by its full name instead, so a caller
    whose keys are full names can give that message without copying the page
    again.

    Attributes:
        full_name_message (Optional[str]): The message naming the field by the
            full name that `ClonePlan`'s `get_full_name` gives, or None when
            the field has no name or `get_full_name` wasn't given.
    """

    full_name_message: Optional[str] = None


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
        self._copies: Dict[int, Optional[PdfObject]] = {}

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

    def get_object(self, reference: IndirectObject) -> Optional[PdfObject]:
        """
        Gets the working copy of a source object, making it on first use.

        pypdf calls this to follow a reference that points at this map.

        Args:
            reference (IndirectObject): A reference to the object.

        Returns:
            Optional[PdfObject]: The working copy, or None when the source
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

    def copy(self, value: Any, reference: Optional[IndirectObject] = None) -> Any:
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
            reference (Optional[IndirectObject]): The reference of the copy,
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
        self, value: PdfObject, result: PdfObject, reference: Optional[IndirectObject]
    ) -> None:
        """Keep backend attributes but point the copy's reference at this map."""
        result.__dict__.update(vars(value))
        if "indirect_reference" in vars(value):
            result.indirect_reference = (
                reference
                if reference is not None
                else self.copy(value.indirect_reference)
            )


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
        self._tables: Optional[
            tuple[Dict[str, Any], Dict[bytes, Any], Dict[str, Any]]
        ] = None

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
    ) -> tuple[Dict[str, Any], Dict[bytes, Any], Dict[str, Any]]:
        """
        Reads the destinations of the catalog's `/Dests` and of its name tree.

        Returns:
            tuple[Dict[str, Any], Dict[bytes, Any], Dict[str, Any]]: The
                destinations of the `/Dests` dictionary, by name without its
                slash, and of the name tree, by the original bytes of each
                string and by the text of each string that pypdf decodes.
        """
        root = self._reader.root_object
        names = self._read_dests(get_dictionary(root, Dests))
        strings, texts = self._read_name_tree(get_dictionary(root, Names))
        return names, strings, texts

    @staticmethod
    def _read_dests(dests: Optional[DictionaryObject]) -> Dict[str, Any]:
        """
        Reads the destinations of the catalog's `/Dests` dictionary.

        Args:
            dests (Optional[DictionaryObject]): The dictionary, or None.

        Returns:
            Dict[str, Any]: The destinations, by name without its slash.
        """
        names: Dict[str, Any] = {}
        if dests is None:
            return names
        for key in dests:
            destination = NamedDestinations._get_destination(dests.raw_get(key))
            if destination is not None:
                names.setdefault(str(key[1:]), destination)
        return names

    @staticmethod
    def _read_name_tree(
        tree: Optional[DictionaryObject],
    ) -> tuple[Dict[bytes, Any], Dict[str, Any]]:
        """
        Reads the destinations of the catalog's name tree.

        Args:
            tree (Optional[DictionaryObject]): The catalog's `/Names`, or None.

        Returns:
            tuple[Dict[bytes, Any], Dict[str, Any]]: The destinations, by the
                original bytes of each string and by the text of each string
                that pypdf decodes.
        """
        strings: Dict[bytes, Any] = {}
        texts: Dict[str, Any] = {}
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
        entries: ArrayObject, strings: Dict[bytes, Any], texts: Dict[str, Any]
    ) -> None:
        """
        Reads the destinations of one node of the name tree.

        Args:
            entries (ArrayObject): The node's `/Names` array, of keys and values.
            strings (Dict[bytes, Any]): The destinations by the original bytes
                of each string, extended in place.
            texts (Dict[str, Any]): The destinations by the text of each string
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


class ClonePlan:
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

    def __init__(
        self,
        source: SourceCopies,
        writer: PdfWriter,
        page_references: Dict[int, IndirectObject],
        select: Optional[Callable[[DictionaryObject], bool]] = None,
        get_full_name: Optional[Callable[[DictionaryObject], str]] = None,
        *,
        input_number: int | None = None,
        destinations: Optional[NamedDestinations] = None,
    ) -> None:
        """
        Plan the transfer of one source PDF into a writer.

        Args:
            source (SourceCopies): The working copies of the source PDF, for
                this writer.
            writer (PdfWriter): The writer the annotations are cloned into.
            page_references (Dict[int, IndirectObject]): The references that
                replace each selected page, keyed by the object numbers of the
                source pages. Other pages are excluded.
            select (Optional[Callable[[DictionaryObject], bool]]): Decides which
                annotations of selected pages are cloned. Defaults to all.
            get_full_name (Optional[Callable[[DictionaryObject], str]]): Gives
                the full name of a source field with a name, for a
                `ParentCycleError`'s `full_name_message`. It is called only
                when that error is raised. Defaults to None.
            input_number (int | None): One-based position in a merge, including
                empty inputs. Defaults to None for other operations.
            destinations (Optional[NamedDestinations]): The named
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
        self._visited: Dict[int, Any] = {}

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
            forbidden.update(self._get_ancestors(page))
        forbidden |= self._excluded_pages

        self.annotations: List[List[tuple[int, Any]]] = []
        self._dropped = self._select_annotations(select)
        self._kept_fields = self._selected_ancestors()
        self._excluded_fields: Dict[int, bool] = {}
        self._field_names: Optional[Dict[str, IndirectObject]] = None
        self._forbidden = (forbidden | self._dropped) - set(self._references)

    def _select_annotations(
        self, select: Optional[Callable[[DictionaryObject], bool]]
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
        select: Optional[Callable[[DictionaryObject], bool]],
        kept: set[int],
        dropped: set[int],
    ) -> tuple[Any, Any, bool]:
        """
        Copies an annotation of a selected page and records whether it is kept.

        Args:
            annot (Any): The entry of the page's `/Annots` array.
            select (Optional[Callable[[DictionaryObject], bool]]): Decides which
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
    ) -> "FieldGraph":
        """Read source links before any working copies are pruned."""
        # FieldGraph uses the entry readers in utils, which imports ClonePlan.
        from .field_graph import FieldGraph  # pylint: disable=import-outside-toplevel

        return FieldGraph.discover(self._source.reader, selection=selection)

    @cached_property
    def _full_graph(self) -> "FieldGraph":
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

    def _get_destination_page(self, destination: Any) -> int | None:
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

    @staticmethod
    def _get_destination_key(obj: DictionaryObject) -> str | None:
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

    @classmethod
    def _get_link_destination(cls, annot: DictionaryObject) -> Any:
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
        if (
            isinstance(action, DictionaryObject)
            and cls._get_destination_key(action) == D
        ):
            return action.raw_get(D)
        return None

    def _is_selected(
        self,
        annot: DictionaryObject,
        select: Optional[Callable[[DictionaryObject], bool]],
    ) -> bool:
        """
        Checks whether an annotation of a selected page is cloned.

        Args:
            annot (DictionaryObject): The annotation dictionary.
            select (Optional[Callable[[DictionaryObject], bool]]): The
                annotation filter, if any.

        Returns:
            bool: False if `select` rejects the annotation or it is a link whose
                destination, explicit or named, is not a selected page,
                otherwise True.
        """
        target = self._get_destination_page(self._get_link_destination(annot))
        return (select is None or select(annot)) and (
            target is None or target in self._pages
        )

    @staticmethod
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

    def _is_excluded(self, value: Any) -> bool:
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

    def _reject(self, path: str, page_number: int | None) -> NoReturn:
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

    def _index_field_names(self, field_names: Dict[str, IndirectObject]) -> None:
        """
        Indexes the source fields by their fully qualified names.

        The first field with a name keeps it. A field stored inline has no
        reference, so it is left out and its kids aren't followed.

        Args:
            field_names (Dict[str, IndirectObject]): The index, filled in place
                with references to the working copies of the fields.
        """
        graph = self._full_graph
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

    def _check_named_targets(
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
            if isinstance(name, str) and self._is_excluded(self._find_field(name)):
                self._reject(entry_path, page_number)

    def _resolve_destination(self, obj: DictionaryObject) -> None:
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
        key = self._get_destination_key(obj)
        if key is None:
            return
        named = self._destinations.get(self._source.peek(obj.raw_get(key)))
        if named is not None:
            obj[NameObject(key)] = self._source.copy(named)

    @staticmethod
    def _get_inherited(
        field: DictionaryObject, key: str, page_number: int, default: Any = None
    ) -> Any:
        """
        Gets an entry of a field or of the nearest dictionary above it that has one.

        It follows the `/Parent` chain as pypdf's `get_inherited` does, but
        raises `ValueError` rather than pypdf's `LimitReachedError` when the
        chain reaches a dictionary a second time before the entry is found. An
        entry found before that is returned, so the same pages are copied. A
        null entry is absent, as ISO 32000-1 specifies, so the lookup continues
        past it. A `/Parent` that doesn't resolve to a dictionary, such as a
        number, null, or a reference to a missing object, which ISO 32000-1
        treats as null, ends the chain.

        Args:
            field (DictionaryObject): A source field.
            key (str): The entry to look up, such as `/Opt`.
            page_number (int): The 1-based source page being guarded.
            default (Any): The value when no dictionary in the chain has the
                entry. Defaults to None.

        Returns:
            Any: The entry's value, or `default`.

        Raises:
            ParentCycleError: If the `/Parent` chain has a cycle before the
                entry is found. It doesn't name the field yet.
        """
        seen = set()
        node: Any = field
        while isinstance(node, DictionaryObject):
            if id(node) in seen:
                msg = (
                    f"Cannot copy page {page_number}: the /Parent chain of the "
                    "field has a cycle."
                )
                raise ParentCycleError(msg)
            seen.add(id(node))
            if get_entry(node, key) is not None:
                return node[key]
            parent = node.get(Parent)
            node = parent.get_object() if parent is not None else None
        return default

    def _prune_kids(self, field: DictionaryObject, page_number: int) -> None:
        """
        Removes kids that are not cloned from a field's `/Kids`.

        The field gets a new `/Kids` array, so the original array stays intact
        for anything else that refers to it, such as an action's `/Fields`,
        and is still checked there. For a button field whose kids are widgets and whose
        `/Opt`, inherited or not, has one entry per kid, the field gets its own `/Opt` with the
        entries of the remaining kids, and their positional states are
        renumbered with `_renumber_states`.

        Args:
            field (DictionaryObject): A source dictionary with `/Kids`.
            page_number (int): The 1-based source page being guarded.

        Raises:
            ParentCycleError: If an inherited entry the field needs is looked
                up along a `/Parent` chain with a cycle before it is found.
                When the field has a name, the message names it by its name,
                and `full_name_message` by its full name if `get_full_name`
                was given.
        """
        kids = cast("ArrayObject", field[Kids])
        keep = [index for index, kid in enumerate(kids) if not self._is_excluded(kid)]
        if len(keep) == len(kids):
            return

        try:
            options = self._get_inherited(field, Opt, page_number, ArrayObject())
            if (
                self._get_inherited(field, FT, page_number) == Btn
                and len(options) == len(kids)
                and all(get_entry(kid.get_object(), Subtype) == Widget for kid in kids)
            ):
                self._renumber_states(
                    field,
                    [kids[index].get_object() for index in keep],
                    keep,
                    page_number,
                )
                field[NameObject(Opt)] = ArrayObject(options[index] for index in keep)
        except ParentCycleError as error:
            name = get_entry(field, T)
            if name is not None:
                if self._get_full_name is not None:
                    # before the message names the field by its name
                    full_label = field_label(self._get_full_name(field))
                    error.full_name_message = f"{full_label}: {error}"
                name_field(error, field_label(name))
            raise
        field[NameObject(Kids)] = ArrayObject(kids[index] for index in keep)

    @staticmethod
    def _renumber_states(
        field: DictionaryObject,
        kids: List[DictionaryObject],
        keep: List[int],
        page_number: int,
    ) -> None:
        """
        Renumbers positional states after a button field's `/Kids` are pruned.

        With `/Opt`, a kid's on-state may be its position in `/Kids`, such as
        `/0` or `/1`. Those names are renumbered to the new positions in each
        remaining kid's `/AS` and normal, rollover, and down appearance
        dictionaries. Each remaining kid gets its own `/AP` dictionary with
        renamed copies of those state dictionaries, so dictionaries shared with
        other fields are not changed. Appearance streams stay shared, and kids
        or appearance types of this field that shared a state dictionary share
        its copy (see `_rename_appearances`). The copies hold the same values as
        the originals, which the guard walks. The field's `/V` and `/DV`, inherited or
        not, are renumbered on the field itself. One naming the position of a
        removed kid is deleted from the field, or set to `/Off` when an
        ancestor would otherwise still supply a value. Other state names are
        kept.

        Args:
            field (DictionaryObject): The button field.
            kids (List[DictionaryObject]): The remaining kids, in order.
            keep (List[int]): The original positions of the remaining kids.
            page_number (int): The 1-based source page being guarded.

        Raises:
            ValueError: If the field's `/V` or `/DV` is looked up along a
                `/Parent` chain with a cycle before it is found.
        """
        states = {
            NameObject(f"/{old}"): NameObject(f"/{new}") for new, old in enumerate(keep)
        }
        ClonePlan._renumber_values(field, states, page_number)

        copies: Dict[int, tuple[DictionaryObject, DictionaryObject]] = {}
        for kid in kids:
            if AS in kid and kid[AS] in states:
                kid[NameObject(AS)] = states[cast("NameObject", kid[AS])]
            if AP in kid:
                kid[NameObject(AP)] = ClonePlan._rename_appearances(
                    cast("DictionaryObject", kid[AP]), states, copies
                )

    @staticmethod
    def _renumber_values(
        field: DictionaryObject,
        states: Dict[NameObject, NameObject],
        page_number: int,
    ) -> None:
        """
        Renumbers a button field's positional `/V` and `/DV`, inherited or not.

        Each is set on the field itself. One naming the position of a removed
        kid is deleted from the field, or set to `/Off` when an ancestor would
        otherwise still supply a value.

        Args:
            field (DictionaryObject): The button field.
            states (Dict[NameObject, NameObject]): The renumbered states.
            page_number (int): The 1-based source page being guarded.

        Raises:
            ValueError: If the field's `/V` or `/DV` is looked up along a
                `/Parent` chain with a cycle before it is found.
        """
        for key in (V, DV):
            value = ClonePlan._get_inherited(field, key, page_number)
            if not (isinstance(value, NameObject) and value[1:].isdigit()):
                continue
            if value in states:
                field[NameObject(key)] = states[value]
                continue
            if key in field:
                del field[key]
            if ClonePlan._get_inherited(field, key, page_number) is not None:
                field[NameObject(key)] = NameObject(Off)

    @staticmethod
    def _rename_appearances(
        appearances: DictionaryObject,
        states: Dict[NameObject, NameObject],
        copies: Dict[int, tuple[DictionaryObject, DictionaryObject]],
    ) -> DictionaryObject:
        """
        Copies a kid's appearance dictionary with renamed state dictionaries.

        The normal, rollover, and down entries that are state dictionaries are
        replaced with copies whose keys are renamed by `states`. A state
        dictionary already copied for another kid or entry of the same field
        reuses that copy. Appearance streams, including entries that are a
        single stream, are kept as they are.

        Args:
            appearances (DictionaryObject): The kid's `/AP` dictionary.
            states (Dict[NameObject, NameObject]): The renamed states.
            copies (Dict[int, tuple[DictionaryObject, DictionaryObject]]): The
                state dictionaries copied so far for the field, with their
                originals kept alive, keyed by the originals' `id`.

        Returns:
            DictionaryObject: The new `/AP` dictionary.
        """
        result = DictionaryObject(
            {key: appearances.raw_get(key) for key in appearances}
        )
        for key in (N, R, D):
            if key not in result:
                continue
            state = result[key]
            if not isinstance(state, DictionaryObject) or isinstance(
                state, StreamObject
            ):
                continue
            if id(state) not in copies:
                entries = [(name, state.raw_get(name)) for name in state]
                copies[id(state)] = (
                    state,
                    DictionaryObject(
                        {name: value for name, value in entries if name not in states}
                        | {
                            states[name]: value
                            for name, value in entries
                            if name in states
                        }
                    ),
                )
            result[NameObject(key)] = copies[id(state)][1]
        return result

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
        if self._is_excluded(value):
            self._reject(path, page_number)

        action = value.get_object()
        if (
            isinstance(action, DictionaryObject)
            and self._get_destination_key(action) == D
            and self._get_destination_page(action.raw_get(D)) in self._excluded_pages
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
        stack: List[tuple[Any, str]] = [(root, path)]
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
    ) -> List[tuple[Any, str]]:
        """
        Applies the plan to a dictionary and its entries.

        Args:
            obj (DictionaryObject): The dictionary, changed in place.
            path (str): Its location, for error messages.
            page_number (int | None): One-based source page, or None to leave
                field `/Kids` unpruned.
            skip (Iterable[str]): Keys that are not followed.

        Returns:
            List[tuple[Any, str]]: The dictionaries and arrays its kept entries
                refer to, with their locations, in entry order.

        Raises:
            ValueError: If an entry refers to excluded content, or a field to
                prune has a `/Parent` cycle before an entry it inherits.
        """
        if page_number is not None and Kids in obj:
            self._prune_kids(obj, page_number)
        self._check_named_targets(obj, path, page_number)
        self._resolve_destination(obj)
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
    ) -> List[tuple[Any, str]]:
        """
        Applies the plan to an array and its items.

        Args:
            obj (ArrayObject): The array, changed in place.
            path (str): Its location, for error messages.
            page_number (int | None): One-based source page, or None to leave
                field `/Kids` unpruned.

        Returns:
            List[tuple[Any, str]]: The dictionaries and arrays its kept items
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

    def clone_annotations(self) -> List[List[Any]]:
        """
        Guards and clones the selected annotations of each source page.

        Returns:
            List[List[Any]]: The cloned annotations, one list per source page.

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
            if key == CO and id(field) not in self._full_graph.nodes:
                continue
            copy = self._source.copy(ref)
            self.guard(copy.get_object(), entry, None)
            copied.append(copy.clone(self._writer))
        return copied
