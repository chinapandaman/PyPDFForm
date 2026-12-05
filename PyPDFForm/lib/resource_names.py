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
from collections.abc import Iterable, Iterator
from itertools import accumulate
from re import compile as compile_pattern
from re import escape, fullmatch
from typing import Dict, List, Optional, Set, Tuple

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
    IX,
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
    I,
    N,
    Pattern,
    Properties,
    R,
    Resources,
    Shading,
    SMask,
    XObject,
)
from .utils import get_array, get_dictionary, get_entry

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
# the entries of an inline image whose value can name a color space resource
_IMAGE_COLOR_SPACES = ("/CS", "/ColorSpace")
# the operator that ends the entries of an inline image
_IMAGE_DATA = b"ID"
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


def has_non_ascii_resource_names(pdf: PdfReader) -> bool:
    """
    Checks whether a resource that content streams can use has a name that isn't ASCII.

    These are the resources of pages, including the ones they inherit, of the
    appearance streams and icons of their annotations, and of the form
    XObjects, tiling patterns, Type 3 fonts, and soft masks that those
    resources lead to, which are the ones `ContentNames` finds. pypdf reads a
    name that isn't UTF-8 as text that isn't ASCII, so without one, there is
    none to rename. Each resource dictionary is read once, so a cycle ends.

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
                pending.extend(_get_appearance_resources(annot))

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
        streams.extend(get_entry(characteristics, key) for key in (I, RI, IX))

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

    Attributes:
        scopes (List[Tuple[Optional[Dictionary], List[Stream]]]): Each content
            stream: the resource dictionary its names are looked up in, if it
            has one, and its streams, in order. A page's content can be
            several streams, and an operator can be in another stream than its
            operands. A stream can be used with several resource
            dictionaries.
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
        self.scopes: List[Tuple[Optional[Dictionary], List[Stream]]] = [
            (scope.resources, _get_streams(scope.content)) for scope in scopes
        ]
        # the number of the page of each content stream
        self._page_numbers = [number for number, _ in found]
        # the pages whose content each order of streams is, which can be given
        # copies of streams, and the orders of other content streams
        self._pages: Dict[_Key, List[Dictionary]] = {}
        self._others: Set[_Key] = set()
        for scope, (_, streams) in zip(scopes, self.scopes, strict=True):
            key = tuple(stream.objgen for stream in streams)
            if scope.kind == "page":
                self._pages.setdefault(key, []).append(scope.content)
            else:
                self._others.add(key)
        # the names that each content stream uses, of each kind
        self._used: List[Dict[str, Set[str]]] = []
        # the kind and name of each name of a resource, by where it is, for
        # each order of streams
        self._uses: Dict[_Key, Dict[_Position, Tuple[str, str]]] = {}
        self._tokens: Dict[Tuple[int, int], List[_Token]] = {}
        self._streams: Dict[Tuple[int, int], Stream] = {}

    def get_undecodable(self) -> Dict[str, List[str]]:
        """
        Gets the names of resources that aren't UTF-8.

        Returns:
            Dict[str, List[str]]: The names of each kind of resource, such as
                `/Font`, in the order they are found.
        """
        result: Dict[str, List[str]] = {kind: [] for kind in RESOURCE_NAME_PREFIXES}
        for resources, _ in self.scopes:
            for kind, entries in _get_entries(resources):
                for name in entries:
                    if is_undecodable(name) and name not in result[kind]:
                        result[kind].append(name)

        return result

    def read(self) -> None:
        """
        Reads the names that the content streams use for resources.

        Each stream is read once, and its names are found once for each order
        of streams it is in, also when several content streams use it.
        """
        found: Dict[_Key, Dict[str, Set[str]]] = {}
        with Pdf.new() as scratch:
            for _, streams in self.scopes:
                key = tuple(stream.objgen for stream in streams)
                if key not in found:
                    found[key] = self._find(scratch, key, streams)
                self._used.append(found[key])

    def _find(
        self, scratch: Pdf, key: _Key, streams: List[Stream]
    ) -> Dict[str, Set[str]]:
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
            Dict[str, Set[str]]: The names that it uses, of each kind of
                resource, such as `/Font`.
        """
        each = []
        for stream in streams:
            if stream.objgen not in self._tokens:
                self._tokens[stream.objgen] = _read_tokens(scratch, stream)
                self._streams[stream.objgen] = stream
            each.append(self._tokens[stream.objgen])
        tokens = (
            each[0] if len(each) == 1 else [token for part in each for token in part]
        )
        # the index in `tokens` where each stream ends
        ends = list(accumulate(len(part) for part in each))

        result: Dict[str, Set[str]] = {kind: set() for kind in RESOURCE_NAME_PREFIXES}
        uses = self._uses[key] = {}
        for index, kind in _find_resource_names(tokens):
            name = _read_name(tokens[index][1])
            result[kind].add(name)
            place = bisect_right(ends, index)
            start = ends[place - 1] if place else 0
            uses[(place, index - start)] = (kind, name)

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
            self.scopes, self._page_numbers, self._used, strict=True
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
        a font on one page and an image on another. A stream keeps the changes
        of a content stream that isn't a page's, or else of the first page,
        and each other page gets a copy with its changes. `read` must be
        called first.

        Args:
            renamed (Dict[str, Dict[str, str]]): The new name of each resource
                to rename, by its old name, for each kind, such as `/Font`.
        """
        for resources, _ in self.scopes:
            for kind, entries in _get_entries(resources):
                for name, new_name in renamed[kind].items():
                    # several content streams can use one dictionary
                    if name in entries:
                        entries[new_name] = entries[name]
                        del entries[name]

        for objgen, variants in self._get_changes(renamed).items():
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
        for key, uses in self._uses.items():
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
        entries = resources[kind] if kind in resources else None  # noqa: SIM401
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
        content = content[Contents] if Contents in content else None  # noqa: SIM401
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


def _read_tokens(scratch: Pdf, stream: Stream) -> List[_Token]:
    """
    Reads the tokens of a content stream.

    The stream's data is read as the content of a form XObject of another
    PDF, since qpdf reads the tokens of a page or of a form XObject.

    Args:
        scratch (Pdf): The other PDF.
        stream (Stream): The content stream, such as a page's.

    Returns:
        List[Tuple[TokenType, bytes]]: The tokens, or none when the data
            can't be read, such as when its filter isn't supported.
    """
    try:
        data = stream.read_bytes()
    except PdfError:
        return []

    recorder = _TokenRecorder()
    Page(scratch.make_stream(data, Subtype=Name(Form))).get_filtered_contents(recorder)
    return recorder.tokens


def _find_resource_names(tokens: List[_Token]) -> Iterator[Tuple[int, str]]:
    """
    Finds the names of resources in the tokens of a content stream.

    An operator's operands are read as qpdf reads them, with each array or
    dictionary as one operand. The entries of an inline image come before
    `ID`, as operands of no operator.

    Args:
        tokens (List[Tuple[TokenType, bytes]]): The tokens.

    Yields:
        Tuple[int, str]: The index of each name of a resource, and the kind
            of the resource, such as `/Font`.
    """
    # each operand: whether it is a name, and the indexes of its names
    operands: List[Tuple[bool, List[int]]] = []
    depth = 0
    for index, (type_, raw) in enumerate(tokens):
        if type_ in _IGNORED:
            continue
        if type_ in _OPENING:
            if not depth:
                operands.append((False, []))
            depth += 1
        elif type_ in _CLOSING:
            depth = max(depth - 1, 0)
        elif depth:
            if type_ == TokenType.name_:
                operands[-1][1].append(index)
        elif type_ == TokenType.word:
            yield from _get_operator_names(raw, operands, tokens)
            operands = []
        else:
            operands.append((type_ == TokenType.name_, [index]))


def _get_operator_names(
    operator: bytes, operands: List[Tuple[bool, List[int]]], tokens: List[_Token]
) -> Iterator[Tuple[int, str]]:
    """
    Gets the names of resources in the operands of an operator.

    Args:
        operator (bytes): The operator, such as `Tf`.
        operands (List[Tuple[bool, List[int]]]): Each operand: whether it is a
            name, and the indexes of the names in it.
        tokens (List[Tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Yields:
        Tuple[int, str]: The index of each name of a resource, and the kind
            of the resource, such as `/Font`.
    """
    if operator == _IMAGE_DATA:
        # a key without a value is ignored
        for key, value in zip(operands[::2], operands[1::2], strict=False):
            if key[0] and _read_name(tokens[key[1][0]][1]) in _IMAGE_COLOR_SPACES:
                yield from ((each, ColorSpace) for each in value[1])
        return

    kind, position = _RESOURCE_OPERANDS.get(operator, ("", 0))
    if kind and len(operands) >= position and operands[-position][0]:
        yield operands[-position][1][0], kind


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
