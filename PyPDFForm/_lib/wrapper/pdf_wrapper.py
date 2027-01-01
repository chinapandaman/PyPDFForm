"""
Wrap a PDF form in `PdfWrapper`, which encapsulates the document and provides
methods for filling, creating, styling and drawing on its form fields,
reading and writing it, and more.

`PdfWrapper` combines one class for each User Guide topic, which the other
modules of this package define, such as `FillMethods` in `fill.py`. Its
`pages` and `PdfArray`, a list of `PdfWrapper` objects that merges them when
sliced or merged, stay here with the classes of the pages, since they use
each other.
"""

from __future__ import annotations

from threading import Lock
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from ..core.cache import cache
from ..core.errors import (
    InvalidInputTypeError,
    InvalidInputValueError,
    InvalidOperationValueError,
    UnsupportedFeatureValueError,
    quote_key,
    signed_pdf_error,
)
from ..core.rules.properties import Boolean
from ..operations.font import get_font_resource_names
from ..operations.merge import rename_collisions
from ..operations.pages import PageSplitter
from ..operations.style.title import read_title
from ..pdf.copying.documents import merge_pdfs
from ..pdf.copying.pruning import ParentCycleError
from ..pdf.fields.keys import get_widget_key
from ..pdf.form_fonts import PageFonts
from ..pdf.versions import get_newest_version, get_version, set_version
from .acro_js import AcroJsMethods
from .annotation import AnnotationMethods
from .coordinate import CoordinateMethods
from .draw import DrawMethods
from .fill import FillMethods
from .font import FontMethods
from .inspect import InspectMethods
from .merge import MergeMethods
from .output import OutputMethods
from .prepare import PrepareMethods
from .remove import RemoveMethods
from .rename import RenameMethods
from .style import StyleMethods
from .version import VersionMethods

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from .core import WrapperArguments


class PdfWrapper(
    OutputMethods,
    CoordinateMethods,
    MergeMethods,
    FontMethods,
    PrepareMethods,
    InspectMethods,
    FillMethods,
    StyleMethods,
    RenameMethods,
    RemoveMethods,
    AnnotationMethods,
    AcroJsMethods,
    DrawMethods,
    VersionMethods,
):
    """
    A class to wrap PDF form operations, providing a simplified interface
    for common tasks such as filling, creating, and manipulating PDF forms.

    The `PdfWrapper` class encapsulates a PDF document and provides methods
    for interacting with its form fields (widgets) and content. It leverages
    lower-level modules within the `PyPDFForm` library to handle the
    underlying PDF manipulation.

    Attributes:
        USER_PARAMS (list): A list of user-configurable parameters and their default values.
            These parameters can be set during initialization using keyword arguments.
            Current parameters include:
                - `use_full_widget_name` (bool): Whether to use the full widget name when
                  filling the form.
                - `need_appearances` (bool): Whether to set the `NeedAppearances` flag in the
                  PDF's AcroForm dictionary.
                - `generate_appearance_streams` (bool): Whether to generate appearance streams
                  with pikepdf for the text fields and dropdowns that need one, such as the ones
                  filled, except for those it can't draw, which PDF viewers draw instead. Other
                  fields keep their appearance streams.
                - `title` (str | None): The title stored in the PDF's document
                  metadata. A non-None value replaces the existing title; None
                  preserves it.
        USER_PARAM_RULES (dict): The rule that checks each user parameter,
            when the wrapper is created and when it is assigned later.

    """

    @property
    def pages(self) -> Sequence[PdfWrapper]:
        """
        Returns a list of `PdfWrapper` objects, each representing a single page in the PDF document.

        This allows you to work with individual pages of the PDF. Each page wrapper
        preserves the page's original widgets and inherits the current wrapper's user
        parameters and PDF version, which is raised for the newer features that
        operations added to the page. A catalog `/Version` override, which the page
        doesn't keep, counts toward that version. Content of other pages is not
        copied: links and GoTo actions to other pages are removed, and a field
        shared with other pages keeps only its widgets on the page. A link or
        GoTo action that goes to a named destination on the page goes straight
        to the place, since the page doesn't keep the names. A page keeps
        the fonts that its fields use and the registered fonts, which are
        registered again on its wrapper, and is encrypted the way this wrapper
        is. It also keeps the catalog's `/Extensions`, which lists what the PDF
        needs beyond its version, such as AES-256 encryption.

        The PDF is read once, when the list is returned, and each page is built
        the first time it is taken from the list or used, so taking one page
        doesn't build the others. Until a page is first used, its type is a
        private subclass of `PdfWrapper`, so `isinstance` already works, and
        it becomes a `PdfWrapper` once built. For a subclass of `PdfWrapper`,
        every page is built when the list is returned instead, so each page
        is of that subclass from the start. The list keeps the PDF and the settings of this
        wrapper as they are now, so later changes to this wrapper don't change
        its pages. Get the list again to see them.

        Returns:
            Sequence[PdfWrapper]: A `PdfArray` with one `PdfWrapper` for each
                page in the PDF.

        Raises:
            UnsupportedFeatureError: If a page refers to content of another
                page in another way, such as an action that resets a field on
                another page, or a field shared with another page has a
                `/Parent` cycle before an entry it inherits. For `PdfWrapper`
                itself, it is raised when that page is taken from the list or
                first used. For a subclass, it is raised when `.pages` is
                accessed, since every page is built then. The error names such
                a field by its full name when `widgets` is keyed by full names.
                It is also a `ValueError`.
            InvalidOperationError: If the PDF is signed, since each page is a
                new PDF, when a page is taken from the list or first used, as
                for `UnsupportedFeatureError`. The list still has an item for
                each page, so `len()` counts them. It is also a `ValueError`.
        """

        with self._staged_read() as source:
            return source._build_pages()  # noqa: SLF001 # pylint: disable=W0212

    def _build_pages(self) -> Sequence[PdfWrapper]:
        """Build the page list from the current stream and settings."""
        if self._signed_pdf is not None:
            # the list counts the pages, but none can be extracted
            return self._list_pages(self._page_count(), _reject_signed_page)
        stream = self._stream
        registered = frozenset(self._font_resources.values())
        # the full name is found only for an error, so the pages are the same
        splitter = PageSplitter(
            stream, lambda field: get_widget_key(field, True), PageFonts(registered)
        )
        version = self._recorded_version()
        # pages don't keep the catalog, so a /Version override moves to the header
        version = get_newest_version([version, splitter.catalog_version]) or version

        # pages are built later, from this wrapper as it is now
        page_class = self.__class__
        # the title comes from the same read, unless a subclass changes how
        # it is read
        own_title = page_class.title is PdfWrapper.title
        params = cast(
            "WrapperArguments",
            {
                param: (
                    read_title(splitter.reader)
                    if param == "title" and own_title
                    else getattr(self, param)
                )
                for param, _ in self.USER_PARAMS
            },
        )
        full_widget_keys = self._full_widget_keys
        baseline_version = self._baseline_version
        encryption = self._encryption
        fonts_without_metrics = dict(self._fonts_without_metrics)
        font_resources = dict(self._font_resources)
        font_register_events = list(self._font_register_events)

        def build(index: int) -> PdfWrapper:
            # Only the source, registered resources and index identify a
            # page. The splitter belongs to this list and isn't cached.
            key = (PageSplitter, stream, registered)
            with _PAGE_LOCKS[hash(stream) % len(_PAGE_LOCKS)]:
                try:
                    each = cache.get_page(
                        key, index, lambda: splitter.get_page_stream(index)
                    )
                except ParentCycleError as error:
                    if full_widget_keys and error.full_name_message is not None:
                        error.args = (error.full_name_message,)
                    raise
            # the stored stream's header may be a PDF writer's default
            page = page_class(set_version(each, get_version(each), version), **params)
            # so features that operations added still raise the page's version
            page._baseline_version = baseline_version  # noqa: SLF001 # pylint: disable=W0212
            page._encryption = encryption  # noqa: SLF001 # pylint: disable=W0212

            # a merged PDF can have fonts that the page doesn't keep
            kept = (
                get_font_resource_names(page._stream)  # noqa: SLF001 # pylint: disable=W0212
                if fonts_without_metrics
                else ()
            )
            page_class._register_fonts(  # noqa: SLF001 # pylint: disable=W0212
                page,
                font_resources,
                font_register_events,
                {
                    name: ttf_stream
                    for name, ttf_stream in fonts_without_metrics.items()
                    if name in kept
                },
            )
            return page

        return self._list_pages(splitter.page_count, build)

    def _list_pages(
        self, count: int, build: Callable[[int], PdfWrapper]
    ) -> Sequence[PdfWrapper]:
        """
        Lists the pages, each built by `build` from its index when it is first used.

        Args:
            count (int): The number of pages.
            build (Callable[[int], PdfWrapper]): Creates the page at an index.

        Returns:
            Sequence[PdfWrapper]: A `PdfArray` with an item for each page.
        """
        if self.__class__ is not PdfWrapper:
            # an unbuilt page is a subclass of PdfWrapper, not of this class,
            # so these pages are built now
            return PdfArray(build(index) for index in range(count))
        lock = Lock()
        result = []
        for index in range(count):
            page = object.__new__(_UnbuiltPage)
            pending = _PendingPage(build, index, lock)
            object.__getattribute__(page, "__dict__")[_PAGE_STATE] = pending
            result.append(page)
        return PdfArray(result)


def _reject_signed_page(index: int) -> PdfWrapper:
    """
    Rejects building a page of a signed PDF, which would be a new PDF.

    Args:
        index (int): The page's index.

    Raises:
        InvalidOperationError: Always. It is also a `ValueError`.
    """
    msg = f"Cannot extract page {index + 1}"
    raise signed_pdf_error(msg)


class MergeResult(NamedTuple):
    """
    The result of `PdfArray.merge`.

    Attributes:
        pdf (PdfWrapper): The merged PDF, a new wrapper.
        names (list[dict]): For each wrapper of the list, in order, the key in
            `pdf` of each key of its `widgets`. An empty wrapper has no
            widgets.
    """

    pdf: PdfWrapper
    names: list[dict]


# Lists of the same PDF share a lock so concurrent requests build a page
# once. A fixed pool keeps no reference to the PDFs it protects.
_PAGE_LOCKS = tuple(Lock() for _ in range(8))


# the attribute of a page of `PdfWrapper.pages` that isn't built yet, which
# holds its `_PendingPage`. It isn't a valid name, so code that sets an
# attribute by name can't use it
_PAGE_STATE = "<PyPDFForm page built when used>"


# held while a built page's attributes and class are given to the object in
# the list, so another thread waits until it has both
_PUBLISH_LOCK = Lock()


class _PendingPage:
    """
    Builds a page of `PdfWrapper.pages` the first time it is used.

    Attributes:
        build_page (Callable[[int], PdfWrapper]): Creates the page at an index.
        index (int): The page's index.
        lock (Lock): Shared by the pages of one list, so a page is built once
            and one page is built at a time.
    """

    def __init__(
        self,
        build_page: Callable[[int], PdfWrapper],
        index: int,
        lock: Lock,
    ) -> None:
        """
        Holds what builds a page.

        Args:
            build_page (Callable[[int], PdfWrapper]): Creates the page at an
                index.
            index (int): The page's index.
            lock (Lock): Shared by the pages of one list.
        """
        super().__init__()
        self.build_page = build_page
        self.index = index
        self.lock = lock

    def build(self, page: _UnbuiltPage) -> None:
        """
        Builds the page, unless another thread has built it.

        The page is created with `build_page`, and the object in the list
        gets its attributes and becomes a `PdfWrapper`. If building raises,
        the object stays as it was, so using it again raises again.

        Args:
            page (_UnbuiltPage): The object in the list.
        """
        with self.lock:
            if object.__getattribute__(page, "__dict__").get(_PAGE_STATE) is self:
                built = self.build_page(self.index)
                with _PUBLISH_LOCK:
                    object.__setattr__(page, "__dict__", vars(built))
                    object.__setattr__(page, "__class__", PdfWrapper)


class _UnbuiltPage(PdfWrapper):
    """
    A page of `PdfWrapper.pages` that isn't built yet.

    `pages` puts one in its list for every page, so code that gets an item of
    the list in any way, such as `operator.concat([], pdf.pages)`, gets a
    page. Reading, setting, or deleting any of its attributes builds it
    first, and that includes the lookups that copying and pickling do. Once
    built, it is a `PdfWrapper`, so other wrappers never run these hooks.
    """

    def __getattribute__(self, name: str) -> Any:
        """
        Builds the page, then gets an attribute as a `PdfWrapper` does.

        Args:
            name (str): The name of the attribute.

        Returns:
            Any: The attribute of the built page.
        """

        _build_page(self)
        return PdfWrapper.__getattribute__(self, name)

    def __setattr__(self, name: str, value: Any) -> None:
        """
        Builds the page, then sets an attribute as a `PdfWrapper` does.

        Args:
            name (str): The name of the attribute.
            value (Any): The value of the attribute.
        """

        _build_page(self)
        PdfWrapper.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        """
        Builds the page, then deletes an attribute as a `PdfWrapper` does.

        Args:
            name (str): The name of the attribute.
        """

        _build_page(self)
        PdfWrapper.__delattr__(self, name)

    def __repr__(self) -> str:
        """
        Describes the page as it will be once built, without building it.

        Python's own `repr` is used, so the address is written the way this
        platform writes it, and only the class name is changed.

        Returns:
            str: What `repr` gives for the built page, the same object.
        """

        unbuilt = f"{_UnbuiltPage.__module__}.{_UnbuiltPage.__qualname__}"
        built = f"{PdfWrapper.__module__}.{PdfWrapper.__qualname__}"
        return object.__repr__(self).replace(unbuilt, built, 1)


def _build_page(page: _UnbuiltPage) -> None:
    """
    Builds a page of `PdfWrapper.pages` that isn't built yet.

    Args:
        page (_UnbuiltPage): The page.

    Raises:
        UnsupportedFeatureError: If the page can't be extracted, as
            `PdfWrapper.pages` describes.
    """
    pending = object.__getattribute__(page, "__dict__").get(_PAGE_STATE)
    if isinstance(pending, _PendingPage):
        pending.build(page)
    # another thread may be giving the page its attributes and class
    with _PUBLISH_LOCK:
        pass


def _build_if_pending(item: object) -> None:
    """
    Builds an item of a `PdfArray` if it is a page that isn't built yet.

    Args:
        item (object): The item.

    Raises:
        UnsupportedFeatureError: If the page can't be extracted, as
            `PdfWrapper.pages` describes.
    """
    if isinstance(item, _UnbuiltPage):
        _build_page(item)


class PdfArray(list):
    """
    A specialized list subclass designed to hold PdfWrapper objects.

    When sliced, this list merges the PdfWrapper objects of the slice,
    returning only the merged PdfWrapper. If the slice is empty, it returns
    None, and if it has one item, that item. For non-slice indexing, it
    behaves like a standard list.

    The list that `PdfWrapper.pages` returns has a page object for every page,
    and each page is built the first time it is used. Taking a page or a
    slice, and looping, build the pages they reach right away, so an error
    that a page raises comes then.
    """

    def __iter__(self) -> Iterator[Any]:
        """
        Iterates over the items as a list does, building each page as it is reached.

        Returns:
            Iterator[Any]: The items in order.
        """

        return self._building(super().__iter__())

    def __reversed__(self) -> Iterator[Any]:
        """
        Iterates over the items backwards as a list does, building each page as it is reached.

        Returns:
            Iterator[Any]: The items in reverse order.
        """

        return self._building(super().__reversed__())

    @staticmethod
    def _building(items: Iterator[Any]) -> Iterator[Any]:
        """
        Yields items, building each page before it is yielded.

        Args:
            items (Iterator[Any]): The list's own iterator.

        Yields:
            Any: Each item.
        """

        for item in items:
            _build_if_pending(item)
            yield item

    def __getitem__(self, key: Any) -> list | Any:
        """
        Retrieves an item or a slice of items from the list.

        If the key is a slice, it merges the PdfWrapper objects in the slice
        and returns the merged PdfWrapper. Unlike `merge`, which also compares
        root names, it renames only the fields whose key or full name an
        earlier item has, by the last part of their own name, so pages of one
        form that share a root field keep their other names.
        If the key is an index, it returns the PdfWrapper at that index.
        In the list that `PdfWrapper.pages` returns, a page is built the first
        time it is taken, and a slice builds only its own pages.

        Args:
            key (int | slice): The index or slice to retrieve.

        Returns:
            PdfWrapper | list | Any: A single merged PdfWrapper if sliced,
                                          or the item at the index if indexed.

        Raises:
            InvalidInputError: If a slice's items can't be merged, as for `merge`.
            InvalidOperationError: If a slice of more than one item has a
                signed PDF, as for `merge`, or a page of `PdfWrapper.pages`
                that is taken is of a signed PDF. It is also a `ValueError`.
            UnsupportedFeatureError: If a page of `PdfWrapper.pages` that is
                taken can't be extracted, as `PdfWrapper.pages` describes.
        """

        if isinstance(key, slice):
            wrappers = super().__getitem__(key)
            for each in wrappers:
                _build_if_pending(each)
            if len(wrappers) > 1:
                merged = PdfArray(wrappers)._merge(widgets_only=True)  # noqa: SLF001
                return merged.pdf
            return wrappers[0] if wrappers else None
        item = super().__getitem__(key)
        _build_if_pending(item)
        return item

    def merge(self, *, fail_on_duplicate_names: bool = False) -> MergeResult:
        """
        Merges all PdfWrapper objects in the list into a new PdfWrapper, naming
        fields predictably.

        The wrappers in the list don't change: queued widget changes are
        applied to copies, so the result has them and the wrappers keep them
        queued, and queued key updates aren't committed. The wrappers that
        aren't empty must all use full widget names or all not. Links to
        internal pages keep pointing to the same pages in the merged PDF. When
        more than one wrapper isn't empty, the merged PDF doesn't keep the
        names of named destinations, so a link that goes to one goes straight
        to the place.

        A field of a wrapper collides when an earlier wrapper has its key, a
        root field with its name, or a field with its full name. Below a root
        field without a name, the outermost fields with one count as root
        fields, and so do the root fields of the widgets on the pages, so
        every full name in the result is unique.

        Colliding fields are renamed: the first part between periods of a
        colliding key or name that isn't empty, such as `a` of `a.x` or `x`
        of `.x`, is replaced by `<part>-<n>` wherever it is a part of a field
        name of the wrapper. Form actions that name a renamed field get its
        new name, but JavaScript doesn't. The fields below a renamed root
        field move with it, and the fields that a key reaches keep one key.
        `n` counts the wrappers that rename the part, so the first of them
        gets `<part>-1` and the next `<part>-2`, skipping a number that would
        give a part of a name or key that a wrapper has, such as `a-1` of a
        field named `a-1.x`, so no new key is one that a wrapper has. A field
        without a name keeps it, and a colliding key or name with only
        periods, such as `.`, can't be renamed.

        With `fail_on_duplicate_names`, a collision raises instead. Each
        wrapper is compared with the earlier wrappers as they are, so the
        error also lists a collision that renaming an earlier wrapper would
        avoid.

        The result has the fonts of every form, so fields keep their fonts. A
        font whose resource name, such as `/F1`, is another font in an earlier
        wrapper gets a new name.

        Empty wrappers are skipped. The result uses the user parameters and
        the names of the registered fonts of the first wrapper that isn't
        empty, and is encrypted the way the first encrypted wrapper is, as
        `read()` describes. Fields without widgets follow the same naming rules
        and have no entries in the returned widget keys. Calculation orders
        refer to the merged fields in input order.
        An empty list gives an empty wrapper, and a list with one wrapper
        that isn't empty an independent copy of it.

        The result's PDF version is the newest of the wrappers' versions.
        Operations still raise it for newer features they added to a wrapper,
        or add later. Of the wrappers' catalogs, the result keeps the newest
        `/Version`, and every extension in `/Extensions`. For an extension
        older than PDF 2.0, such as Adobe's, it keeps only the highest level.

        Args:
            fail_on_duplicate_names (bool): Whether to raise when fields
                collide, rather than renaming them. Defaults to False.

        Returns:
            MergeResult: The merged PDF and, for each wrapper, the keys of its
                widgets in the merged PDF.

        Raises:
            InvalidInputError: If an item isn't a `PdfWrapper`, or
                `fail_on_duplicate_names` isn't a boolean, which is also a
                `TypeError`, or wrappers that aren't empty differ in
                `use_full_widget_name`, which is also a `ValueError`.
            InvalidOperationError: If a wrapper is of a signed PDF, even the
                only one, since the result is a new PDF, or if
                `fail_on_duplicate_names` is True and fields collide. The error
                lists the colliding keys of each wrapper, then the colliding
                root names that aren't the start of one of them and the other
                colliding full names. It is also a `ValueError`.
            UnsupportedFeatureError: If fields are renamed and a colliding
                key or name has only periods, such as `.`, or if a field list
                or calculation order has invalid types. Also raised if page
                content or another copied object refers to the source page
                tree or indirect AcroForm. It is also a `ValueError`.
        """

        Boolean().check(
            fail_on_duplicate_names,
            "PdfArray.merge argument 'fail_on_duplicate_names'",
        )
        return self._merge(fail_on_duplicate_names=fail_on_duplicate_names)

    def _check_items(self) -> None:
        """
        Checks that every item is a `PdfWrapper` whose PDF isn't signed.

        Raises:
            InvalidInputError: If an item isn't a `PdfWrapper`. It is also a
                `TypeError`.
            InvalidOperationError: If an item's PDF is signed. It is also a
                `ValueError`.
        """
        for i, each in enumerate(self):
            if not isinstance(each, PdfWrapper):
                msg = f"PdfArray item {i} must be a PdfWrapper, not {type(each).__name__}."
                raise InvalidInputTypeError(msg)
        for i, each in enumerate(self):
            if each._signed_pdf is not None:  # noqa: SLF001 # pylint: disable=W0212
                msg = f"Cannot merge PdfArray item {i}"
                raise signed_pdf_error(msg)

    def _merge(
        self, *, fail_on_duplicate_names: bool = False, widgets_only: bool = False
    ) -> MergeResult:
        """
        Merges the wrappers, as `merge` describes.

        Args:
            fail_on_duplicate_names (bool): Whether to raise when fields
                collide, rather than renaming them. Defaults to False.
            widgets_only (bool): Whether only the keys and full names of widgets
                collide, not root names, as for a slice. Defaults to False.

        Returns:
            MergeResult: The merged PDF and the keys in it.
        """

        self._check_items()
        if not self:
            return MergeResult(PdfWrapper(), [])

        # pylint: disable=W0212
        filled = [i for i, each in enumerate(self) if each._stream]  # noqa: SLF001
        # Every item was validated above. We only use integer indexes here,
        # so PdfArray's special behavior for slices doesn't apply.
        wrappers = cast("Sequence[PdfWrapper]", self)
        first = wrappers[filled[0] if filled else 0]
        use_full_widget_name = first.use_full_widget_name
        for i in filled:
            if wrappers[i].use_full_widget_name != use_full_widget_name:
                msg = (
                    f"PdfArray.merge needs one use_full_widget_name, but "
                    f"item {filled[0]} has {use_full_widget_name} and item {i} "
                    f"has {not use_full_widget_name}."
                )
                raise InvalidInputValueError(msg)

        # a wrapper with queued widget changes is read through a copy, which
        # applies them, so the wrapper keeps them queued
        read = [
            each._copy(pending=True)  # noqa: SLF001
            if any(widget.hooks_to_trigger for widget in each.widgets.values())
            else each
            for each in self
        ]
        streams = [each._read() for each in read]  # noqa: SLF001
        renamed = rename_collisions(
            streams, use_full_widget_name, not fail_on_duplicate_names, widgets_only
        )
        if fail_on_duplicate_names and any(renamed.collisions):
            msg = (
                "PdfArray.merge argument 'fail_on_duplicate_names' is True, but "
                "fields have the same names as an earlier input's: "
                f"{_describe_by_input(renamed.collisions)}."
            )
            raise InvalidOperationValueError(msg)
        if any(renamed.unrenamable):
            msg = (
                "PdfArray.merge can't rename a name or key with only "
                "periods, but these collide with an earlier input's: "
                f"{_describe_by_input(renamed.unrenamable)}."
            )
            raise UnsupportedFeatureValueError(msg)

        if len(filled) > 1:
            fonts_without_metrics: dict[str, bytes] = {
                fonts.get(name, cast("str", name)): ttf_stream
                for each, fonts in zip(read, renamed.fonts, strict=True)
                for name, ttf_stream in each._fonts_without_metrics.items()  # noqa: SLF001
            }
            # the first that is encrypted, so an encrypted input's permissions
            # are kept
            encryption = next(
                (
                    each._encryption  # noqa: SLF001
                    for each in self
                    if each._encryption is not None  # noqa: SLF001
                ),
                None,
            )
            # Private, so merging keeps wrapper state without a public method.
            pdf = first._from_merged(  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
                merge_pdfs(renamed.streams),
                fonts_without_metrics,
                encryption,
                [read[i] for i in filled],
                [streams[i] for i in filled],
            )
        elif filled and read[filled[0]] is not first:
            pdf = read[filled[0]]  # the copy, already independent
        else:
            pdf = first._copy()  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
        return MergeResult(pdf, renamed.names)


def _describe_by_input(names: list[list[str]]) -> str:
    """
    Describes the names of fields of each input, for an error.

    Args:
        names (list[list[str]]): The names of each input.

    Returns:
        str: Such as `input 1 has 'a', 'b'; input 2 has 'c'`, leaving out the
            inputs without names.
    """
    return "; ".join(
        f"input {i} has {', '.join(quote_key(name) for name in each)}"
        for i, each in enumerate(names)
        if each
    )
