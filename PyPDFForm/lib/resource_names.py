# -*- coding: utf-8 -*-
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
writes it. `has_non_ascii_resource_names` checks with pypdf whether any name
can need one, and `ContentNames` finds and renames them with pikepdf, which
keeps the bytes of names.
"""

from bisect import bisect_right
from collections.abc import Generator, Iterable, Iterator
from itertools import accumulate
from re import compile as compile_pattern
from re import escape, fullmatch
from typing import Dict, List, NamedTuple, Optional, Set, Tuple, cast
from zlib import decompressobj
from zlib import error as zlib_error

from pikepdf import (
    Array,
    Dictionary,
    Name,
    Page,
    Pdf,
    PdfError,
    Stream,
    Token,
    TokenFilter,
    TokenType,
)
from pypdf import PdfReader
from pypdf.generic import DictionaryObject, StreamObject

from .constants import (
    AP,
    DR,
    IX,
    KEY_I,
    MK,
    RESOURCE_NAME_PREFIXES,
    RI,
    Annots,
    ColorSpace,
    Contents,
    D,
    ExtGState,
    Font,
    Form,
    G,
    N,
    Pattern,
    Properties,
    R,
    Resources,
    Shading,
    SMask,
    Subtype,
    Widget,
    XObject,
)
from .pypdf_adapter import get_array, get_dictionary, get_entry

# the operators that use a resource: its kind, and the position of the operand
# that names it, counted from the end, since viewers such as Poppler use the
# last operands of an operator that has too many
_RESOURCE_OPERANDS: Dict[bytes, Tuple[str, int]] = {
    b"Tf": (Font, 2),
    b"Do": (XObject, 1),
    b"gs": (ExtGState, 1),
    b"cs": (ColorSpace, 1),
    b"CS": (ColorSpace, 1),
    b"scn": (Pattern, 1),
    b"SCN": (Pattern, 1),
    b"sh": (Shading, 1),
    b"BDC": (Properties, 1),
    b"DP": (Properties, 1),
}
# the operator that ends the entries of an inline image
_IMAGE_DATA = b"ID"
# the keys of the entries of an inline image that how a viewer reads its data
# depends on, by their abbreviations
_IMAGE_KEYS = {
    "/W": "/Width",
    "/H": "/Height",
    "/BPC": "/BitsPerComponent",
    "/CS": "/ColorSpace",
    "/IM": "/ImageMask",
    "/F": "/Filter",
    "/L": "/Length",
}
# the device color spaces, with their abbreviations, and the number of
# components of each
_INLINE_SPACES = {
    "/G": 1,
    "/DeviceGray": 1,
    "/RGB": 3,
    "/DeviceRGB": 3,
    "/CMYK": 4,
    "/DeviceCMYK": 4,
}
# the color space resource that takes the place of each device color space,
# if a page has it
_DEFAULT_SPACES = {
    "/G": "/DefaultGray",
    "/DeviceGray": "/DefaultGray",
    "/RGB": "/DefaultRGB",
    "/DeviceRGB": "/DefaultRGB",
    "/CMYK": "/DefaultCMYK",
    "/DeviceCMYK": "/DefaultCMYK",
}
# the number of components of each color space family that has a fixed number
_COMPONENTS = {
    **_INLINE_SPACES,
    "/CalGray": 1,
    "/CalRGB": 3,
    "/Lab": 3,
    "/Indexed": 1,
    "/I": 1,
    "/Separation": 1,
}
_INDEXED = ("/I", "/Indexed")
_HEX_FILTERS = ("/AHx", "/ASCIIHexDecode")
_A85_FILTERS = ("/A85", "/ASCII85Decode")
_FLATE_FILTERS = ("/Fl", "/FlateDecode")
# the most bytes that the data of an inline image is inflated to, to find its
# end
_MAX_INFLATED = 1 << 26
_INLINE_IMAGE = TokenType.inline_image
_WORD = TokenType.word
_NAME = TokenType.name_
_OPENING = (TokenType.array_open, TokenType.dict_open, TokenType.brace_open)
_CLOSING = (TokenType.array_close, TokenType.dict_close, TokenType.brace_close)
# qpdf ends the tokens of each stream with eof, which can be inside an operation
_IGNORED = (TokenType.space, TokenType.comment, TokenType.eof)
_ESCAPED_BYTE = compile_pattern(rb"#([0-9A-Fa-f]{2})")

# a token of a content stream: its type and bytes
_Token = Tuple[TokenType, bytes]
# the object numbers and generations of the streams of a content stream, in
# order
_Key = Tuple[Tuple[int, int], ...]
# where a name is in a content stream: the place of its stream in the order,
# and the token's index in that stream
_Position = Tuple[int, int]
# the new bytes of tokens of a stream, by their indexes, in order
_Changes = Tuple[Tuple[int, bytes], ...]


class _Operand(NamedTuple):
    """
    An operand in the tokens of a content stream.

    Attributes:
        is_name (bool): Whether it is a name.
        token_index (int): The index of its token, or of the token that opens
            it, for an array or a dictionary.
        items (List[int]): For an array or a dictionary, the index of each of
            its items, or of the token that opens it, for an array or a
            dictionary in it.
    """

    is_name: bool
    token_index: int
    items: List[int]


class _ImageSize(NamedTuple):
    """
    An unfiltered inline image whose size depends on the color space resources of its page.

    Attributes:
        color_space (str): The name of its color space.
        width (int): Its width in samples.
        height (int): Its height in samples.
        bits (int): The bits of each component.
        length (int): The length of its data, as qpdf reads it.
    """

    color_space: str
    width: int
    height: int
    bits: int
    length: int


class _UnclearImageError(Exception):
    """Raised when qpdf can't be sure where the data of an inline image ends."""


def has_non_ascii_resource_names(pdf: PdfReader) -> bool:
    """
    Checks whether a resource that content streams can use has a name that isn't ASCII.

    These are the resources of pages, including the ones they inherit, of the
    appearance streams and icons of their annotations, and of the form
    XObjects, tiling patterns, Type 3 fonts, and soft masks that those
    resources lead to, which are the ones `ContentNames` finds. The fonts
    that annotations other than widgets have of their own (`/DR`), which
    `load_form` also renames, are checked too. pypdf reads a name that isn't
    UTF-8 as text that isn't ASCII, so without one, there is none to rename.
    Each resource dictionary is read once, so a cycle ends.

    Args:
        pdf (PdfReader): The PDF.

    Returns:
        bool: True if a name isn't ASCII.
    """
    pending: List[Optional[DictionaryObject]] = []
    for page in pdf.pages:
        # pypdf gives a page the resources it inherits
        pending.append(get_dictionary(page, Resources))
        for annot in get_array(page, Annots):
            annot = annot.get_object()
            if isinstance(annot, DictionaryObject):
                pending.extend(_get_annotation_resources(annot))

    return _has_non_ascii_names(pending)


def _get_annotation_resources(
    annot: DictionaryObject,
) -> List[Optional[DictionaryObject]]:
    """
    Gets the resources of an annotation that `has_non_ascii_resource_names` checks.

    Args:
        annot (DictionaryObject): The annotation.

    Returns:
        List[Optional[DictionaryObject]]: The resources of its appearance
            streams and icons, as `_get_appearance_resources` gives them,
            and its own fonts unless it is a widget.
    """
    result = _get_appearance_resources(annot)
    own = get_dictionary(annot, DR)
    if own is not None and get_entry(annot, Subtype) != Widget:
        result.append(own)
    return result


def _has_non_ascii_names(pending: List[Optional[DictionaryObject]]) -> bool:
    """
    Checks the names in resource dictionaries, and in the ones they lead to.

    Args:
        pending (List[Optional[DictionaryObject]]): The resource dictionaries
            to start from, with None for a stream without one. The list is
            used up.

    Returns:
        bool: True if a name isn't ASCII.
    """
    seen: Set[int] = set()
    while pending:
        resources = pending.pop()
        if resources is None or id(resources) in seen:
            continue
        seen.add(id(resources))
        for kind in RESOURCE_NAME_PREFIXES:
            entries = get_dictionary(resources, kind)
            if entries is None:
                continue
            if not all(name.isascii() for name in entries):
                return True
            pending.extend(_get_inner_resources(kind, entries))

    return False


def _get_appearance_resources(
    annot: DictionaryObject,
) -> List[Optional[DictionaryObject]]:
    """
    Gets the resources of an annotation's appearance streams and icons.

    These are its normal, rollover, and down appearances (`/AP`), each a
    stream or a dictionary of streams by appearance state, and the icons of
    a push button (`/MK`).

    Args:
        annot (DictionaryObject): The annotation, such as a widget.

    Returns:
        List[Optional[DictionaryObject]]: The resource dictionary of each
            stream, or None for a stream without one.
    """
    streams: List[object] = []
    appearances = get_dictionary(annot, AP)
    for key in (N, R, D):
        value = get_entry(appearances, key) if appearances is not None else None
        if isinstance(value, StreamObject):
            streams.append(value)
        elif isinstance(value, DictionaryObject):
            streams.extend(each.get_object() for each in value.values())
    characteristics = get_dictionary(annot, MK)
    if characteristics is not None:
        streams.extend(get_entry(characteristics, key) for key in (KEY_I, RI, IX))

    return [
        get_dictionary(each, Resources)
        for each in streams
        if isinstance(each, StreamObject)
    ]


def _get_inner_resources(
    kind: str, entries: DictionaryObject
) -> List[Optional[DictionaryObject]]:
    """
    Gets the resources of the content streams that resources lead to.

    These are form XObjects, tiling patterns, Type 3 fonts, whose glyphs are
    content streams, and the groups of soft masks of graphics states. Any
    such resource with resources of its own is followed, which finds more
    than the ones that are content streams, such as an image with resources.

    Args:
        kind (str): The kind of the resources, such as `/XObject`.
        entries (DictionaryObject): The resources of that kind, by name.

    Returns:
        List[Optional[DictionaryObject]]: Their resource dictionaries, with
            None for a resource without one.
    """
    if kind not in (XObject, Pattern, Font, ExtGState):
        return []

    result = []
    for value in entries.values():
        value = value.get_object()
        if kind == ExtGState and isinstance(value, DictionaryObject):
            mask = get_dictionary(value, SMask)
            value = get_dictionary(mask, G) if mask is not None else None
        if isinstance(value, DictionaryObject):
            result.append(get_dictionary(value, Resources))

    return result


def is_undecodable(name: str) -> bool:
    """
    Checks whether a name that pikepdf reads isn't UTF-8.

    pikepdf reads each byte of a name that isn't UTF-8 as a surrogate, such as
    `\\udcba` for the byte `0xBA`.

    Args:
        name (str): The name, such as `/F1`.

    Returns:
        bool: True if it isn't UTF-8.
    """
    return any("\udc80" <= each <= "\udcff" for each in name)


def get_new_name(names: Iterable[str], prefix: str) -> str:
    """
    Gets the lowest numbered name with a prefix that isn't one of some names.

    Only names that are exactly the prefix followed by ASCII decimal digits
    take a number.

    Args:
        names (Iterable[str]): The names, such as the names of the fonts of a
            PDF.
        prefix (str): The prefix, such as `/F`.

    Returns:
        str: The name, such as `/F2`.
    """
    taken = set()
    for name in names:
        if isinstance(name, str) and fullmatch(rf"{escape(prefix)}[0-9]+", name):
            taken.add(int(name[len(prefix) :]))

    number = 1
    while number in taken:
        number += 1
    return f"{prefix}{number}"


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
        self._scopes: List[Tuple[Optional[Dictionary], List[Stream]]] = [
            (scope.resources, _get_streams(scope.content)) for scope in scopes
        ]
        # the number of the page of each content stream, and whether it is
        # the page's content
        self._page_numbers = [number for number, _ in found]
        self._is_page = [scope.kind == "page" for scope in scopes]
        # the order of streams of each content stream
        self._keys: List[_Key] = [
            tuple(stream.objgen for stream in streams) for _, streams in self._scopes
        ]
        # the pages whose content each order of streams is, which can be given
        # copies of streams, and the orders of other content streams
        self._pages: Dict[_Key, List[Dictionary]] = {}
        self._others: Set[_Key] = set()
        for scope, key in zip(scopes, self._keys, strict=True):
            if scope.kind == "page":
                self._pages.setdefault(key, []).append(
                    cast("Dictionary", scope.content)
                )
            else:
                self._others.add(key)
        # the names that each content stream uses, of each kind
        self._used: List[Dict[str, Set[str]]] = []
        # the kind and name of each name of a resource, by where it is, for
        # each order of streams
        self._uses: Dict[_Key, Dict[_Position, Tuple[str, str]]] = {}
        self._tokens: Dict[Tuple[int, int], List[_Token]] = {}
        self._streams: Dict[Tuple[int, int], Stream] = {}
        # the streams that can't be read
        self._unreadable: Set[Tuple[int, int]] = set()
        # the inline images of each order of streams whose size depends on the
        # color space resources of their page
        self._sizes: Dict[_Key, List[_ImageSize]] = {}
        # the orders of streams that can't be read for sure, which keep their
        # bytes
        self._unread: Set[_Key] = set()
        # the kind and name of each resource that isn't renamed
        self._kept: Set[Tuple[str, str]] = set()

    def get_undecodable(self) -> Dict[str, List[str]]:
        """
        Gets the names of resources that aren't UTF-8, and that can be renamed.

        Before `read`, every such name can be. After it, the names that
        `read` keeps can't.

        Returns:
            Dict[str, List[str]]: The names of each kind of resource, such as
                `/Font`, in the order they are found.
        """
        result: Dict[str, List[str]] = {kind: [] for kind in RESOURCE_NAME_PREFIXES}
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
        as `_check_image` describes, since what follows can be samples, or
        whose data qpdf finds no end of. Such a content stream keeps its
        bytes, as `rename` describes. Whether an image is too short depends on
        its page, and a content stream that is unread on one page is unread on
        every page with its streams in that order, since they get the same
        changes.
        """
        found: Dict[_Key, Optional[Dict[str, Set[str]]]] = {}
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
        self, scratch: Pdf, key: _Key, streams: List[Stream]
    ) -> Optional[Dict[str, Set[str]]]:
        """
        Finds the names of resources in a content stream, and records where they are.

        Args:
            scratch (Pdf): Another PDF, to read the tokens of streams in, as
                `_read_tokens` describes.
            key (Tuple[Tuple[int, int], ...]): The object numbers and
                generations of its streams.
            streams (List[Stream]): The streams of the content stream, in
                order.

        Returns:
            Optional[Dict[str, Set[str]]]: The names that it uses, of each
                kind of resource, such as `/Font`, or None when it can't be
                read for sure, as `read` describes.
        """
        each = []
        for stream in streams:
            if stream.objgen not in self._tokens and (
                stream.objgen not in self._unreadable
            ):
                tokens = _read_tokens(scratch, stream)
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

        result: Dict[str, Set[str]] = {kind: set() for kind in RESOURCE_NAME_PREFIXES}
        uses: Dict[_Position, Tuple[str, str]] = {}
        sizes: List[_ImageSize] = []
        try:
            for index, kind in _find_resource_names(tokens, sizes):
                name = _read_name(tokens[index][1])
                result[kind].add(name)
                place = bisect_right(ends, index)
                start = ends[place - 1] if place else 0
                uses[(place, index - start)] = (kind, name)
        except _UnclearImageError:
            return None

        self._uses[key] = uses
        self._sizes[key] = sizes
        return result

    def _get_unclear_scopes(self) -> Set[int]:
        """
        Gets the content streams with an inline image whose data can be too short.

        The image's size depends on the number of components of its color
        space, which a viewer such as Poppler looks up in the resources of
        any content stream on its page, as `get_names` describes, also for a
        device color space, and which `_count_most_components` counts. Its
        data must be as long as the most components need.

        Returns:
            Set[int]: The indexes of the content streams.
        """
        spaces: Dict[int, Dict[str, List[object]]] = {}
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
                count = _count_most_components(
                    spaces.get(number, {}), image.color_space
                )
                if count is None or image.length < _get_size(
                    image.width, image.height, image.bits, count
                ):
                    result.add(index)

        return result

    def get_names(self, kind: str, name: str) -> Set[str]:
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
            Set[str]: The names.
        """
        # the names on each page
        pages: Dict[int, Set[str]] = {}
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

    def rename(self, renamed: Dict[str, Dict[str, str]]) -> None:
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
            renamed (Dict[str, Dict[str, str]]): The new name of each resource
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
        self, objgen: Tuple[int, int], variants: Dict[_Changes, List[Tuple[_Key, int]]]
    ) -> None:
        """
        Writes the changes that renaming makes to a stream.

        Args:
            objgen (Tuple[int, int]): The stream's object number and
                generation.
            variants (Dict[Tuple[Tuple[int, bytes], ...],
                List[Tuple[Tuple[Tuple[int, int], ...], int]]]): Its places in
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
        self, renamed: Dict[str, Dict[str, str]]
    ) -> Dict[Tuple[int, int], Dict[_Changes, List[Tuple[_Key, int]]]]:
        """
        Gets the changes that renaming makes to each stream.

        A content stream that can't be read for sure needs no changes.

        Args:
            renamed (Dict[str, Dict[str, str]]): The new name of each resource
                to rename, as `rename` takes them.

        Returns:
            Dict[Tuple[int, int], Dict[Tuple[Tuple[int, bytes], ...],
                List[Tuple[Tuple[Tuple[int, int], ...], int]]]]: For each
                stream, by its object number and generation, its places in
                orders of streams, by the new bytes of its tokens there, in
                the order they are found.
        """
        result: Dict[Tuple[int, int], Dict[_Changes, List[Tuple[_Key, int]]]] = {}
        for key in dict.fromkeys(self._keys):
            uses = {} if key in self._unread else self._uses[key]
            each: List[Dict[int, bytes]] = [{} for _ in key]
            for (place, index), (kind, name) in uses.items():
                if name in renamed[kind]:
                    each[place][index] = renamed[kind][name].encode()
            for place, objgen in enumerate(key):
                variant = tuple(sorted(each[place].items()))
                result.setdefault(objgen, {}).setdefault(variant, []).append(
                    (key, place)
                )

        return result


def _rename_entries(entries: Dictionary, renamed: Dict[str, str]) -> None:
    """
    Renames the resources of one kind in a resource dictionary, in place.

    Args:
        entries (Dictionary): The resources of the kind, by name.
        renamed (Dict[str, str]): The new name of each resource of the kind
            to rename, by its old name.
    """
    for name, new_name in renamed.items():
        # several content streams can use one dictionary
        if name in entries:
            entries[new_name] = entries[name]
            del entries[name]


def _get_entries(resources: Optional[Dictionary]) -> Iterator[Tuple[str, Dictionary]]:
    """
    Gets the resources of each kind in a resource dictionary.

    Args:
        resources (Optional[Dictionary]): The resource dictionary, or None.

    Yields:
        Tuple[str, Dictionary]: The kind, such as `/Font`, and its resources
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


def _get_streams(content: object) -> List[Stream]:
    """
    Gets the streams of a content stream that `content_scopes` finds.

    Args:
        content (object): A stream, or a page's dictionary, whose `/Contents`
            is a stream or an array of streams.

    Returns:
        List[Stream]: The streams, in order.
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


class _TokenRecorder(TokenFilter):
    """
    Records the tokens of a content stream, which qpdf reads.

    Attributes:
        tokens (List[Tuple[TokenType, bytes]]): The type and bytes of each
            token, so joining the bytes gives the stream.
    """

    def __init__(self) -> None:
        """
        Initializes the tokens, of no stream yet.
        """
        super().__init__()
        self.tokens: List[_Token] = []

    def handle_token(self, token: Token) -> Token:
        """
        Records a token and keeps it.

        Args:
            token (Token): The token.

        Returns:
            Token: The token, unchanged.
        """
        self.tokens.append((token.type_, token.raw_value))
        return token


def _read_tokens(scratch: Pdf, stream: Stream) -> Optional[List[_Token]]:
    """
    Reads the tokens of a content stream.

    The stream's data is read as the content of a form XObject of another
    PDF, since qpdf reads the tokens of a page or of a form XObject.

    Args:
        scratch (Pdf): The other PDF.
        stream (Stream): The content stream, such as a page's.

    Returns:
        Optional[List[Tuple[TokenType, bytes]]]: The tokens, or None when the
            data can't be read, such as when its filter isn't supported.
    """
    try:
        data = stream.read_bytes()
    except PdfError:
        return None

    recorder = _TokenRecorder()
    Page(scratch.make_stream(data, Subtype=Name(Form))).get_filtered_contents(recorder)
    return recorder.tokens


def _find_resource_names(
    tokens: List[_Token], sizes: List[_ImageSize]
) -> Iterator[Tuple[int, str]]:
    """
    Finds the names of resources in the tokens of a content stream.

    An operator's operands are read as qpdf reads them, with each array or
    dictionary as one operand. The entries of an inline image come before
    `ID`, as operands of no operator, and its data, which must end in its
    stream, is checked as `_check_image` describes. Only the word `ID` has
    the bytes `ID`, and it must not be in an array or a dictionary.

    Args:
        tokens (List[Tuple[TokenType, bytes]]): The tokens.
        sizes (List[_ImageSize]): The inline images whose size depends on the
            color space resources of their page, which these are added to.

    Yields:
        Tuple[int, str]: The index of each name of a resource, and the kind
            of the resource, such as `/Font`.

    Raises:
        _UnclearImageError: When qpdf can't be sure where the data of an
            inline image ends.
    """
    operands: List[_Operand] = []
    # the entries of the inline image whose data comes next, if one does
    entries: Optional[Dict[str, _Operand]] = None
    depth = 0
    for index, (type_, raw) in enumerate(tokens):
        if type_ in _IGNORED:
            continue
        if entries is not None:
            # the image's data comes right after ID, unless qpdf finds no end
            # of it in its stream
            data = raw if type_ == _INLINE_IMAGE else None
            _check_image(entries, data, tokens, sizes)
            entries = None
        elif raw == _IMAGE_DATA:
            entries = yield from _start_image(operands, tokens, depth)
            operands = []
        elif type_ == _WORD and not depth:
            yield from _get_operator_names(raw, operands)
            operands = []
        else:
            depth = _read_operand(operands, depth, index, type_)


def _start_image(
    operands: List[_Operand], tokens: List[_Token], depth: int
) -> Generator[Tuple[int, str], None, Dict[str, _Operand]]:
    """
    Reads an inline image's entries, at the `ID` before its data.

    Args:
        operands (List[_Operand]): The operands before `ID`.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.
        depth (int): How many arrays and dictionaries `ID` is in.

    Yields:
        Tuple[int, str]: The index of the name of each color space resource,
            and `/ColorSpace`, as `_get_image_names` gives them.

    Returns:
        Dict[str, _Operand]: The entries, as `_read_image_entries` gives them.

    Raises:
        _UnclearImageError: When `ID` is in an array or a dictionary, or as
            `_read_image_entries` describes.
    """
    if depth:
        # in an array or a dictionary, where viewers don't read it as the
        # start of an image's data
        raise _UnclearImageError
    entries = _read_image_entries(operands, tokens)
    yield from _get_image_names(entries, tokens)
    return entries


def _read_operand(
    operands: List[_Operand], depth: int, index: int, type_: TokenType
) -> int:
    """
    Reads an operand's token, or a token in an array or a dictionary.

    Args:
        operands (List[_Operand]): The operands of the next operator, which
            the token is added to, as an operand or as an item of the last
            one.
        depth (int): How many arrays and dictionaries the token is in.
        index (int): The index of the token.
        type_ (TokenType): The type of the token.

    Returns:
        int: How many arrays and dictionaries the next token is in.
    """
    if type_ in _CLOSING:
        return max(depth - 1, 0)
    if depth == 1:
        operands[-1].items.append(index)
    if type_ in _OPENING:
        if not depth:
            operands.append(_Operand(False, index, []))
        return depth + 1
    if not depth:
        operands.append(_Operand(type_ == _NAME, index, []))
    return depth


def _get_operator_names(
    operator: bytes, operands: List[_Operand]
) -> Iterator[Tuple[int, str]]:
    """
    Gets the name of a resource in the operands of an operator.

    Args:
        operator (bytes): The operator, such as `Tf`.
        operands (List[_Operand]): Its operands.

    Yields:
        Tuple[int, str]: The index of the name of a resource, and the kind
            of the resource, such as `/Font`.
    """
    kind, position = _RESOURCE_OPERANDS.get(operator, ("", 0))
    if kind and len(operands) >= position and operands[-position].is_name:
        yield operands[-position].token_index, kind


def _read_image_entries(
    operands: List[_Operand], tokens: List[_Token]
) -> Dict[str, _Operand]:
    """
    Reads the entries of an inline image, the operands before `ID`.

    Args:
        operands (List[_Operand]): The operands.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Returns:
        Dict[str, _Operand]: The value of each entry, by its key, such as
            `/Width`, which is given for its abbreviation, such as `/W`.

    Raises:
        _UnclearImageError: When it has a key that isn't a name, which Poppler
            skips alone, or a key without a value, where Poppler reads the
            image's data as more entries, or when it has an entry twice, also
            once with its abbreviation, since a viewer can read either value.
    """
    if len(operands) % 2 or not all(key.is_name for key in operands[::2]):
        raise _UnclearImageError

    result: Dict[str, _Operand] = {}
    for key, value in zip(operands[::2], operands[1::2], strict=True):
        name = _read_name(tokens[key.token_index][1])
        name = _IMAGE_KEYS.get(name, name)
        if name in result:
            raise _UnclearImageError
        result[name] = value

    return result


def _get_image_names(
    entries: Dict[str, _Operand], tokens: List[_Token]
) -> Iterator[Tuple[int, str]]:
    """
    Gets the names of color space resources in the entries of an inline image.

    Its color space can be the name of one, and the base of an indexed color
    space, `[/I base hival lookup]`, can be one too. Other names in an array,
    such as the colorant of a separation color space, name no resource.

    Args:
        entries (Dict[str, _Operand]): The entries, as `_read_image_entries`
            gives them.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Yields:
        Tuple[int, str]: The index of the name of each color space resource,
            and `/ColorSpace`.
    """
    space = entries.get(ColorSpace)
    if space is not None and space.is_name:
        yield space.token_index, ColorSpace
    elif (
        space is not None
        and _is_indexed(space, tokens)
        and tokens[space.items[1]][0] == TokenType.name_
    ):
        yield space.items[1], ColorSpace


def _is_indexed(space: _Operand, tokens: List[_Token]) -> bool:
    """
    Checks whether the color space of an inline image is an indexed one.

    Args:
        space (_Operand): The value of its color space entry.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Returns:
        bool: True for an array whose first item is `/I` or `/Indexed`, and
            that has a base.
    """
    return (
        tokens[space.token_index][0] == TokenType.array_open
        and len(space.items) > 1
        and tokens[space.items[0]][0] == TokenType.name_
        and _read_name(tokens[space.items[0]][1]) in _INDEXED
    )


def _check_image(
    entries: Dict[str, _Operand],
    data: Optional[bytes],
    tokens: List[_Token],
    sizes: List[_ImageSize],
) -> None:
    """
    Checks that the data of an inline image ends where qpdf finds `EI`.

    qpdf ends the data at the first `EI` that the bytes after it seem to
    follow, which can be in the samples, and viewers such as Poppler read as
    many bytes as the image needs, and then look for `EI`. So the data, as
    qpdf reads it, must have no other `EI`, and all the bytes the image
    needs: for a filtered image, the end of what its first filter decodes,
    as `_has_end` describes, and for an unfiltered one, as many as its size
    needs, as `_check_samples` describes. A viewer can also read the length
    that PDF 2.0 gives an image, which must not be longer than the data.

    When qpdf finds no end of the data in its stream, it reads the next
    stream of a page's content from its start, where a viewer reads the
    rest of the data.

    Args:
        entries (Dict[str, _Operand]): The image's entries, as
            `_read_image_entries` gives them.
        data (Optional[bytes]): Its data, as qpdf reads it, or None when
            qpdf finds no end of it.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.
        sizes (List[_ImageSize]): The inline images whose size depends on the
            color space resources of their page, which this one is added to
            if it is one.

    Raises:
        _UnclearImageError: When the data can end elsewhere.
    """
    if data is None or b"EI" in data:
        raise _UnclearImageError
    length = _read_count(entries, tokens, "/Length")
    if length is not None and length > len(data):
        raise _UnclearImageError
    image_filter = _get_first_filter(entries, tokens)
    if image_filter is None:
        _check_samples(entries, data, tokens, sizes)
    elif not _has_end(image_filter, data):
        raise _UnclearImageError


def _check_samples(
    entries: Dict[str, _Operand],
    data: bytes,
    tokens: List[_Token],
    sizes: List[_ImageSize],
) -> None:
    """
    Checks that the data of an unfiltered inline image has all of its samples.

    An image mask and an image with an indexed color space have one color
    component. An image whose color space is a name has as many as the color
    space it names on its page, which can be a resource also when it is a
    device color space, so it is added to the images that `ContentNames`
    checks with the resources of the page.

    Args:
        entries (Dict[str, _Operand]): The image's entries, as
            `_read_image_entries` gives them.
        data (bytes): Its data, as qpdf reads it.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.
        sizes (List[_ImageSize]): The inline images whose size depends on the
            color space resources of their page.

    Raises:
        _UnclearImageError: When its size can't be read, or the data can be
            too short.
    """
    mask = entries.get("/ImageMask")
    is_mask = mask is not None and tokens[mask.token_index][1] == b"true"
    space = entries.get(ColorSpace)
    width = _read_count(entries, tokens, "/Width")
    height = _read_count(entries, tokens, "/Height")
    bits = 1 if is_mask else _read_count(entries, tokens, "/BitsPerComponent")
    if width is None or height is None or bits is None:
        raise _UnclearImageError

    if is_mask or (space is not None and _is_indexed(space, tokens)):
        if len(data) < _get_size(width, height, bits, 1):
            raise _UnclearImageError
    elif space is not None and space.is_name:
        name = _read_name(tokens[space.token_index][1])
        sizes.append(_ImageSize(name, width, height, bits, len(data)))
    else:
        raise _UnclearImageError


def _get_first_filter(
    entries: Dict[str, _Operand], tokens: List[_Token]
) -> Optional[str]:
    """
    Gets the first filter of an inline image, which decodes its data first.

    Args:
        entries (Dict[str, _Operand]): The image's entries, as
            `_read_image_entries` gives them.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Returns:
        Optional[str]: Its name, such as `/Fl`, None when the image has no
            filter, or an empty string when its filter can't be read, such as
            an empty array.
    """
    value = entries.get("/Filter")
    if value is None:
        return None
    if value.is_name:
        first = value.token_index
    elif tokens[value.token_index][0] == TokenType.array_open and value.items:
        first = value.items[0]
    else:
        return ""
    return _read_name(tokens[first][1]) if tokens[first][0] == TokenType.name_ else ""


def _has_end(image_filter: str, data: bytes) -> bool:
    """
    Checks whether the data of an inline image has the end that its filter decodes.

    Args:
        image_filter (str): The image's first filter, such as `/Fl`.
        data (bytes): Its data.

    Returns:
        bool: True when the filter is ASCIIHexDecode and the data has `>`,
            ASCII85Decode and it has `~>`, or FlateDecode and it has the end
            of the compressed data. False for any other filter.
    """
    if image_filter in _HEX_FILTERS:
        return b">" in data
    if image_filter in _A85_FILTERS:
        return b"~>" in data
    return image_filter in _FLATE_FILTERS and _has_inflated_end(data)


def _has_inflated_end(data: bytes) -> bool:
    """
    Checks whether data compressed with zlib ends in it.

    The data is inflated in parts, and at most `_MAX_INFLATED` bytes of it.

    Args:
        data (bytes): The data.

    Returns:
        bool: True if the compressed data ends in it.
    """
    decompressor = decompressobj()
    remaining = data
    inflated = 0
    try:
        while remaining and not decompressor.eof and inflated <= _MAX_INFLATED:
            inflated += len(decompressor.decompress(remaining, 1 << 16))
            remaining = decompressor.unconsumed_tail
    except zlib_error:
        return False
    return decompressor.eof


def _read_count(
    entries: Dict[str, _Operand], tokens: List[_Token], key: str
) -> Optional[int]:
    """
    Reads a positive integer entry of an inline image, such as its width.

    Args:
        entries (Dict[str, _Operand]): The image's entries, as
            `_read_image_entries` gives them.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.
        key (str): The entry's key, such as `/Width`.

    Returns:
        Optional[int]: The integer, or None when it isn't a positive integer.
    """
    value = entries.get(key)
    if value is None or tokens[value.token_index][0] != TokenType.integer:
        return None
    number = int(tokens[value.token_index][1])
    return number if number > 0 else None


def _count_most_components(spaces: Dict[str, List[object]], name: str) -> Optional[int]:
    """
    Counts the most color components that a name can give an inline image on a page.

    Poppler looks the name up in the color space resources of the page, also
    a device color space's, and uses it as a device color space if none has
    it. A device color space is replaced by the default color space of its
    kind, such as `/DefaultRGB`, if the page has one.

    Args:
        spaces (Dict[str, List[object]]): The color space resources of the
            page, by name, with every one that has each name.
        name (str): The name, such as `/CS1` or `/DeviceRGB`.

    Returns:
        Optional[int]: The number, or None when any of them can't be counted.
    """
    found: List[object] = spaces.get(name, [])
    families = [_get_family(space) for space in found] if found else [name]
    counts = [_count_components(space) for space in found] or [_INLINE_SPACES.get(name)]
    for family in families:
        default = _DEFAULT_SPACES.get(family, "")
        counts.extend(_count_components(space) for space in spaces.get(default, []))

    known = [count for count in counts if count is not None]
    return max(known) if len(known) == len(counts) else None


def _get_family(space: object) -> str:
    """
    Gets the family of a color space, such as `/ICCBased`.

    Args:
        space (object): The color space, as pikepdf reads it.

    Returns:
        str: The family, or an empty string when it has none.
    """
    family = space[0] if isinstance(space, Array) and len(space) > 0 else space
    return _read_name(family.unparse()) if isinstance(family, Name) else ""


def _count_components(space: object) -> Optional[int]:
    """
    Counts the color components of a color space resource.

    Args:
        space (object): The color space, as pikepdf reads it.

    Returns:
        Optional[int]: The number, or None when it can't be counted.
    """
    name = _get_family(space)
    if isinstance(space, Array) and len(space) > 1:
        if name == "/ICCBased" and isinstance(space[1], Stream) and N in space[1]:
            count = space[1][N]
            return count if isinstance(count, int) and count > 0 else None
        if name == "/DeviceN" and isinstance(space[1], Array):
            return len(space[1])
    return _COMPONENTS.get(name)


def _get_size(width: int, height: int, bits: int, components: int) -> int:
    """
    Gets the number of bytes of the samples of an unfiltered image.

    Args:
        width (int): Its width in samples.
        height (int): Its height in samples.
        bits (int): The bits of each component.
        components (int): The number of color components.

    Returns:
        int: The number of bytes, with each row starting at a byte.
    """
    return height * ((width * components * bits + 7) // 8)


def _read_name(raw: bytes) -> str:
    """
    Reads a name as pikepdf reads the names of resources.

    Args:
        raw (bytes): The name as a content stream writes it, such as
            `/F#BA#DA`.

    Returns:
        str: The name, with each byte that isn't UTF-8 as a surrogate.
    """
    return _ESCAPED_BYTE.sub(
        lambda match: bytes.fromhex(match[1].decode()), raw
    ).decode("utf-8", "surrogateescape")
