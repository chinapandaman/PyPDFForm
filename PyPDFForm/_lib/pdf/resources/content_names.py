"""
Keeps the resources that content streams use when pypdf writes a PDF.

A content stream, such as a page's or a field's appearance stream, uses a
resource by its name, such as the font `/F1` in `/F1 12 Tf`, which is looked
up in the stream's resources (`/Resources`). Viewers compare the two names by
their bytes. pypdf writes every name in UTF-8, and reads a name that isn't
UTF-8 in another encoding, such as GBK. So writing the PDF changes such a
name in the resources, but not in the content stream, whose bytes pypdf keeps,
and the content loses the resource.

`load_form` gives such resources new names when a PDF is opened, before pypdf
writes it. `detection.has_non_ascii_resource_names` checks with pypdf whether
any name can need one, and `ContentNames` finds and renames them with pikepdf,
which keeps the bytes of names.
"""

from bisect import bisect_right
from collections.abc import Iterator
from itertools import accumulate
from typing import TYPE_CHECKING, cast

from pikepdf import Array, Dictionary, Pdf, Stream, TokenType

from ...core.constants import RESOURCE_NAME_PREFIXES
from ...core.pdf_names import ColorSpace, Contents
from .detection import is_undecodable
from .inline_images import (
    ImageSize,
    UnclearImageError,
    check_image,
    count_most_components,
    get_size,
    start_image,
)
from .tokens import (
    Operand,
    RawToken,
    get_operator_names,
    read_name,
    read_operand,
    read_tokens,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


# the operator that ends the entries of an inline image
_IMAGE_DATA = b"ID"
_INLINE_IMAGE = TokenType.inline_image
_WORD = TokenType.word
# qpdf ends the tokens of each stream with eof, which can be inside an operation
_IGNORED = (TokenType.space, TokenType.comment, TokenType.eof)
# the object numbers and generations of the streams of a content stream, in
# order
_Key = tuple[tuple[int, int], ...]
# where a name is in a content stream: the place of its stream in the order,
# and the token's index in that stream
_Position = tuple[int, int]
# the new bytes of tokens of a stream, by their indexes, in order
_Changes = tuple[tuple[int, bytes], ...]


class ContentNames:
    """
    The resources that the content streams of a PDF use, and the names in them.

    The content streams are the ones that pikepdf's `content_scopes` finds: the
    content of pages, form XObjects, the appearance streams and icons of
    annotations, tiling patterns, the glyphs of Type 3 fonts, and the groups of
    soft masks.
    """

    def __init__(self, pdf: Pdf) -> None:
        """
        Finds the content streams of a PDF and their resources.

        The content streams of each page are found, also the ones that pages
        share, which the PDF's `content_scopes` gives only for the first page
        that has them, since what a name in them is depends on the page, as
        `get_names` describes.

        Args:
            pdf (Pdf): The PDF, as pikepdf reads it.
        """
        super().__init__()
        self._pdf = pdf
        found = [
            (number, scope)
            for number, page in enumerate(pdf.pages)
            for scope in page.content_scopes()
        ]
        scopes = [scope for _, scope in found]
        # each content stream: the resource dictionary its names are looked up
        # in, if it has one, and its streams, in order; a page's content can
        # be several streams, and an operator can be in another stream than
        # its operands, and a stream can be used with several resource
        # dictionaries
        self._scopes: list[tuple[Dictionary | None, list[Stream]]] = [
            (scope.resources, _get_streams(scope.content)) for scope in scopes
        ]
        # the number of the page of each content stream, and whether it is
        # the page's content
        self._page_numbers = [number for number, _ in found]
        self._is_page = [scope.kind == "page" for scope in scopes]
        # the order of streams of each content stream
        self._keys: list[_Key] = [
            tuple(stream.objgen for stream in streams) for _, streams in self._scopes
        ]
        # the pages whose content each order of streams is, which can be given
        # copies of streams, and the orders of other content streams
        self._pages: dict[_Key, list[Dictionary]] = {}
        self._others: set[_Key] = set()
        for scope, key in zip(scopes, self._keys, strict=True):
            if scope.kind == "page":
                self._pages.setdefault(key, []).append(
                    cast("Dictionary", scope.content)
                )
            else:
                self._others.add(key)
        # the names that each content stream uses, of each kind
        self._used: list[dict[str, set[str]]] = []
        # the kind and name of each name of a resource, by where it is, for
        # each order of streams
        self._uses: dict[_Key, dict[_Position, tuple[str, str]]] = {}
        self._tokens: dict[tuple[int, int], list[RawToken]] = {}
        self._streams: dict[tuple[int, int], Stream] = {}
        # the streams that can't be read
        self._unreadable: set[tuple[int, int]] = set()
        # the inline images of each order of streams whose size depends on the
        # color space resources of their page
        self._sizes: dict[_Key, list[ImageSize]] = {}
        # the orders of streams that can't be read for sure, which keep their
        # bytes
        self._unread: set[_Key] = set()
        # the kind and name of each resource that isn't renamed
        self._kept: set[tuple[str, str]] = set()

    def get_undecodable(self) -> dict[str, list[str]]:
        """
        Gets the names of resources that aren't UTF-8, and that can be renamed.

        Before `read`, every such name can be. After it, the names that
        `read` keeps can't.

        Returns:
            dict[str, list[str]]: The names of each kind of resource, such as
                `/Font`, in the order they are found.
        """
        result: dict[str, list[str]] = {kind: [] for kind in RESOURCE_NAME_PREFIXES}
        for resources, _ in self._scopes:
            for kind, entries in _get_entries(resources):
                for name in cast("Iterable[str]", entries):
                    if (
                        is_undecodable(name)
                        and name not in result[kind]
                        and (kind, name) not in self._kept
                    ):
                        result[kind].append(name)

        return result

    def read(self) -> None:
        """
        Reads the names that the content streams use for resources.

        Each stream is read once, and its names are found once for each order
        of streams it is in, also when several content streams use it.

        Where qpdf can't read a content stream for sure, the names in it are
        unknown, so the names of the resources that it can use are kept,
        wherever they are. A page's content uses the page's resources. Any
        other content stream can also use the resources of the content
        streams that draw it, as `get_names` describes, which aren't known,
        so the names in each resource dictionary of each content stream on
        its page are kept. These are the content streams that qpdf can't
        decode, such as one with an unsupported filter, and the ones with an
        inline image whose data qpdf can't be sure ends where it finds `EI`,
        as `check_image` describes, since what follows can be samples, or
        whose data qpdf finds no end of. Such a content stream keeps its
        bytes, as `rename` describes. Whether an image is too short depends on
        its page, and a content stream that is unread on one page is unread on
        every page with its streams in that order, since they get the same
        changes.
        """
        found: dict[_Key, dict[str, set[str]] | None] = {}
        with Pdf.new() as scratch:
            for (_, streams), key in zip(self._scopes, self._keys, strict=True):
                if key not in found:
                    found[key] = self._find(scratch, key, streams)
                used = found[key]
                if used is None:
                    used = {kind: set() for kind in RESOURCE_NAME_PREFIXES}
                self._used.append(used)

        # copies of streams are made for each order of streams, so a content
        # stream whose image is too short on one page is unread on every page
        self._unread = {key for key, used in found.items() if used is None}
        self._unread.update(self._keys[index] for index in self._get_unclear_scopes())
        # the content streams that can't be read for sure, by their indexes
        unread = {index for index, key in enumerate(self._keys) if key in self._unread}
        # the pages where every name is kept
        pages = {
            self._page_numbers[index] for index in unread if not self._is_page[index]
        }
        self._kept = {
            (kind, name)
            for index, ((resources, _), number) in enumerate(
                zip(self._scopes, self._page_numbers, strict=True)
            )
            if index in unread or number in pages
            for kind, entries in _get_entries(resources)
            for name in cast("Iterable[str]", entries)
        }

    def _find(
        self, scratch: Pdf, key: _Key, streams: list[Stream]
    ) -> dict[str, set[str]] | None:
        """
        Finds the names of resources in a content stream, and records where they are.

        Args:
            scratch (Pdf): Another PDF, to read the tokens of streams in, as
                `read_tokens` describes.
            key (tuple[tuple[int, int], ...]): The object numbers and
                generations of its streams.
            streams (list[Stream]): The streams of the content stream, in
                order.

        Returns:
            dict[str, set[str]] | None: The names that it uses, of each
                kind of resource, such as `/Font`, or None when it can't be
                read for sure, as `read` describes.
        """
        each = []
        for stream in streams:
            if stream.objgen not in self._tokens and (
                stream.objgen not in self._unreadable
            ):
                tokens = read_tokens(scratch, stream)
                if tokens is None:
                    self._unreadable.add(stream.objgen)
                else:
                    self._tokens[stream.objgen] = tokens
                    self._streams[stream.objgen] = stream
            if stream.objgen in self._unreadable:
                return None
            each.append(self._tokens[stream.objgen])
        tokens = (
            each[0] if len(each) == 1 else [token for part in each for token in part]
        )
        # the index in `tokens` where each stream ends
        ends = list(accumulate(len(part) for part in each))

        result: dict[str, set[str]] = {kind: set() for kind in RESOURCE_NAME_PREFIXES}
        uses: dict[_Position, tuple[str, str]] = {}
        sizes: list[ImageSize] = []
        try:
            for index, kind in _find_resource_names(tokens, sizes):
                name = read_name(tokens[index][1])
                result[kind].add(name)
                place = bisect_right(ends, index)
                start = ends[place - 1] if place else 0
                uses[(place, index - start)] = (kind, name)
        except UnclearImageError:
            return None

        self._uses[key] = uses
        self._sizes[key] = sizes
        return result

    def _get_unclear_scopes(self) -> set[int]:
        """
        Gets the content streams with an inline image whose data can be too short.

        The image's size depends on the number of components of its color
        space, which a viewer such as Poppler looks up in the resources of
        any content stream on its page, as `get_names` describes, also for a
        device color space, and which `count_most_components` counts. Its
        data must be as long as the most components need.

        Returns:
            set[int]: The indexes of the content streams.
        """
        spaces: dict[int, dict[str, list[object]]] = {}
        for (resources, _), number in zip(
            self._scopes, self._page_numbers, strict=True
        ):
            entries = dict(_get_entries(resources)).get(ColorSpace)
            for name, space in entries.items() if entries is not None else ():
                spaces.setdefault(number, {}).setdefault(name, []).append(space)

        result = set()
        for index, (key, number) in enumerate(
            zip(self._keys, self._page_numbers, strict=True)
        ):
            for image in self._sizes.get(key, ()):
                count = count_most_components(spaces.get(number, {}), image.color_space)
                if count is None or image.length < get_size(
                    image.width, image.height, image.bits, count
                ):
                    result.add(index)

        return result

    def get_names(self, kind: str, name: str) -> set[str]:
        """
        Gets the names that a new name for a resource can't be.

        These are the names of the resources of its kind, and the names of
        that kind that content streams use, also when they aren't resources,
        such as a missing font, of every content stream on each page where
        the resource's name is. A viewer can look a name that a content stream
        uses up in the resources of any content stream that draws it, up to
        the page: Poppler looks in each of them in turn, from the content
        stream's own resources to the page's, also for a name that its own
        resources don't have, and pikepdf uses the page's for a form XObject
        without resources. A new name that one of them has would take the
        place of the old one. Acrobat looks up the names of an appearance
        stream without resources in the AcroForm's fonts, which the caller
        avoids. `read` must be called first.

        Args:
            kind (str): The kind of the resource, such as `/Font`.
            name (str): Its name.

        Returns:
            set[str]: The names.
        """
        # the names on each page
        pages: dict[int, set[str]] = {}
        for (resources, _), number, used in zip(
            self._scopes, self._page_numbers, self._used, strict=True
        ):
            names = pages.setdefault(number, set())
            entries = dict(_get_entries(resources)).get(kind)
            names.update(entries.keys() if entries is not None else (), used[kind])

        result = set()
        for names in pages.values():
            if name in names:
                result.update(names)

        return result

    def rename(self, renamed: dict[str, dict[str, str]]) -> None:
        """
        Renames resources, and the content streams that use them.

        Each resource dictionary is changed where it is, and a name is renamed
        in every content stream, so content streams and resource dictionaries
        that are shared stay the same. Every other byte of a content stream is
        kept.

        A stream that pages share can need different changes on each page,
        when what a name in it is depends on the next stream, which can name
        a font on one page and an image on another. A content stream that
        `read` can't read for sure needs no changes, so that its bytes are
        kept. A stream keeps the changes of a content stream that isn't a
        page's, or else of the first page, and each other page gets a copy
        with its changes, or with no changes. `read` must be called first.

        The names that `read` keeps aren't renamed.

        Args:
            renamed (dict[str, dict[str, str]]): The new name of each resource
                to rename, by its old name, for each kind, such as `/Font`.
        """
        renamed = {
            kind: {
                name: new_name
                for name, new_name in each.items()
                if (kind, name) not in self._kept
            }
            for kind, each in renamed.items()
        }
        for resources, _ in self._scopes:
            for kind, entries in _get_entries(resources):
                _rename_entries(entries, renamed[kind])

        for objgen, variants in self._get_changes(renamed).items():
            # a stream without changes is kept, also one that can't be read,
            # which has no tokens
            if any(variants):
                self._write_variants(objgen, variants)

    def _write_variants(
        self, objgen: tuple[int, int], variants: dict[_Changes, list[tuple[_Key, int]]]
    ) -> None:
        """
        Writes the changes that renaming makes to a stream.

        Args:
            objgen (tuple[int, int]): The stream's object number and
                generation.
            variants (dict[tuple[tuple[int, bytes], ...],
                list[tuple[tuple[tuple[int, int], ...], int]]]): Its places in
                orders of streams, by the new bytes of its tokens there, as
                `_get_changes` gives them, with at least one change.
        """
        # a stream that isn't only a page's can't be replaced by a copy,
        # and the content streams that it is all of have the same changes
        kept = next(
            (
                variant
                for variant, places in variants.items()
                if any(key in self._others for key, _ in places)
            ),
            next(iter(variants)),
        )
        tokens = self._tokens[objgen]
        for variant, places in variants.items():
            new_bytes = dict(variant)
            data = b"".join(
                new_bytes.get(index, raw) for index, (_, raw) in enumerate(tokens)
            )
            if variant == kept:
                if variant:
                    self._streams[objgen].write(data)
                continue
            copy = self._pdf.make_stream(data)
            for key, place in places:
                for page in self._pages[key]:
                    _replace_stream(page, place, copy)

    def _get_changes(
        self, renamed: dict[str, dict[str, str]]
    ) -> dict[tuple[int, int], dict[_Changes, list[tuple[_Key, int]]]]:
        """
        Gets the changes that renaming makes to each stream.

        A content stream that can't be read for sure needs no changes.

        Args:
            renamed (dict[str, dict[str, str]]): The new name of each resource
                to rename, as `rename` takes them.

        Returns:
            dict[tuple[int, int], dict[tuple[tuple[int, bytes], ...],
                list[tuple[tuple[tuple[int, int], ...], int]]]]: For each
                stream, by its object number and generation, its places in
                orders of streams, by the new bytes of its tokens there, in
                the order they are found.
        """
        result: dict[tuple[int, int], dict[_Changes, list[tuple[_Key, int]]]] = {}
        for key in dict.fromkeys(self._keys):
            uses = {} if key in self._unread else self._uses[key]
            each: list[dict[int, bytes]] = [{} for _ in key]
            for (place, index), (kind, name) in uses.items():
                if name in renamed[kind]:
                    each[place][index] = renamed[kind][name].encode()
            for place, objgen in enumerate(key):
                variant = tuple(sorted(each[place].items()))
                result.setdefault(objgen, {}).setdefault(variant, []).append(
                    (key, place)
                )

        return result


def _rename_entries(entries: Dictionary, renamed: dict[str, str]) -> None:
    """
    Renames the resources of one kind in a resource dictionary, in place.

    Args:
        entries (Dictionary): The resources of the kind, by name.
        renamed (dict[str, str]): The new name of each resource of the kind
            to rename, by its old name.
    """
    for name, new_name in renamed.items():
        # several content streams can use one dictionary
        if name in entries:
            entries[new_name] = entries[name]
            del entries[name]


def _get_entries(resources: Dictionary | None) -> Iterator[tuple[str, Dictionary]]:
    """
    Gets the resources of each kind in a resource dictionary.

    Args:
        resources (Dictionary | None): The resource dictionary, or None.

    Yields:
        tuple[str, Dictionary]: The kind, such as `/Font`, and its resources
            by name.
    """
    if resources is None:
        return
    for kind in RESOURCE_NAME_PREFIXES:
        # pikepdf's get is many times slower when the key is missing
        if kind not in resources:
            continue
        entries = resources[kind]
        if isinstance(entries, Dictionary):
            yield kind, entries


def _get_streams(content: object) -> list[Stream]:
    """
    Gets the streams of a content stream that `content_scopes` finds.

    Args:
        content (object): A stream, or a page's dictionary, whose `/Contents`
            is a stream or an array of streams.

    Returns:
        list[Stream]: The streams, in order.
    """
    if isinstance(content, Dictionary):
        # pikepdf's get is many times slower when the key is missing
        if Contents not in content:
            return []
        content = content[Contents]
    if isinstance(content, Array):
        return [each for each in content if isinstance(each, Stream)]
    return [content] if isinstance(content, Stream) else []


def _replace_stream(page: Dictionary, place: int, stream: Stream) -> None:
    """
    Replaces a stream of a page's content, as `_get_streams` finds them.

    Args:
        page (Dictionary): The page's dictionary.
        place (int): The place of the stream among the page's streams.
        stream (Stream): The new stream.
    """
    content = page[Contents]
    if isinstance(content, Array):
        indexes = [
            index for index, each in enumerate(content) if isinstance(each, Stream)
        ]
        content[indexes[place]] = stream
    else:
        page[Contents] = stream


def _find_resource_names(
    tokens: list[RawToken], sizes: list[ImageSize]
) -> Iterator[tuple[int, str]]:
    """
    Finds the names of resources in the tokens of a content stream.

    An operator's operands are read as qpdf reads them, with each array or
    dictionary as one operand. The entries of an inline image come before
    `ID`, as operands of no operator, and its data, which must end in its
    stream, is checked as `check_image` describes. Only the word `ID` has
    the bytes `ID`, and it must not be in an array or a dictionary.

    Args:
        tokens (list[tuple[TokenType, bytes]]): The tokens.
        sizes (list[ImageSize]): The inline images whose size depends on the
            color space resources of their page, which these are added to.

    Yields:
        tuple[int, str]: The index of each name of a resource, and the kind
            of the resource, such as `/Font`.

    Raises:
        UnclearImageError: When qpdf can't be sure where the data of an
            inline image ends.
    """
    operands: list[Operand] = []
    # the entries of the inline image whose data comes next, if one does
    entries: dict[str, Operand] | None = None
    depth = 0
    for index, (type_, raw) in enumerate(tokens):
        if type_ in _IGNORED:
            continue
        if entries is not None:
            # the image's data comes right after ID, unless qpdf finds no end
            # of it in its stream
            data = raw if type_ == _INLINE_IMAGE else None
            check_image(entries, data, tokens, sizes)
            entries = None
        elif raw == _IMAGE_DATA:
            entries = yield from start_image(operands, tokens, depth)
            operands = []
        elif type_ == _WORD and not depth:
            yield from get_operator_names(raw, operands)
            operands = []
        else:
            depth = read_operand(operands, depth, index, type_)
