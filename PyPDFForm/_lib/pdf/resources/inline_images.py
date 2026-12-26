"""
Find where the data of an inline image ends, so that the tokens after it are
read as viewers read them, and the color space resources that the size of an
image's data depends on.
"""

from collections.abc import Generator, Iterator
from typing import NamedTuple
from zlib import decompressobj
from zlib import error as zlib_error

from pikepdf import Array, Name, Stream, TokenType

from ...core.pdf_names import ColorSpace, N
from .tokens import Operand, RawToken, read_name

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


class ImageSize(NamedTuple):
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


class UnclearImageError(Exception):
    """Raised when qpdf can't be sure where the data of an inline image ends."""


def start_image(
    operands: list[Operand], tokens: list[RawToken], depth: int
) -> Generator[tuple[int, str], None, dict[str, Operand]]:
    """
    Reads an inline image's entries, at the `ID` before its data.

    Args:
        operands (list[Operand]): The operands before `ID`.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.
        depth (int): How many arrays and dictionaries `ID` is in.

    Yields:
        tuple[int, str]: The index of the name of each color space resource,
            and `/ColorSpace`, as `_get_image_names` gives them.

    Returns:
        dict[str, Operand]: The entries, as `_read_image_entries` gives them.

    Raises:
        UnclearImageError: When `ID` is in an array or a dictionary, or as
            `_read_image_entries` describes.
    """
    if depth:
        # in an array or a dictionary, where viewers don't read it as the
        # start of an image's data
        raise UnclearImageError
    entries = _read_image_entries(operands, tokens)
    yield from _get_image_names(entries, tokens)
    return entries


def _read_image_entries(
    operands: list[Operand], tokens: list[RawToken]
) -> dict[str, Operand]:
    """
    Reads the entries of an inline image, the operands before `ID`.

    Args:
        operands (list[Operand]): The operands.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Returns:
        dict[str, Operand]: The value of each entry, by its key, such as
            `/Width`, which is given for its abbreviation, such as `/W`.

    Raises:
        UnclearImageError: When it has a key that isn't a name, which Poppler
            skips alone, or a key without a value, where Poppler reads the
            image's data as more entries, or when it has an entry twice, also
            once with its abbreviation, since a viewer can read either value.
    """
    if len(operands) % 2 or not all(key.is_name for key in operands[::2]):
        raise UnclearImageError

    result: dict[str, Operand] = {}
    for key, value in zip(operands[::2], operands[1::2], strict=True):
        name = read_name(tokens[key.token_index][1])
        name = _IMAGE_KEYS.get(name, name)
        if name in result:
            raise UnclearImageError
        result[name] = value

    return result


def _get_image_names(
    entries: dict[str, Operand], tokens: list[RawToken]
) -> Iterator[tuple[int, str]]:
    """
    Gets the names of color space resources in the entries of an inline image.

    Its color space can be the name of one, and the base of an indexed color
    space, `[/I base hival lookup]`, can be one too. Other names in an array,
    such as the colorant of a separation color space, name no resource.

    Args:
        entries (dict[str, Operand]): The entries, as `_read_image_entries`
            gives them.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Yields:
        tuple[int, str]: The index of the name of each color space resource,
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


def _is_indexed(space: Operand, tokens: list[RawToken]) -> bool:
    """
    Checks whether the color space of an inline image is an indexed one.

    Args:
        space (Operand): The value of its color space entry.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Returns:
        bool: True for an array whose first item is `/I` or `/Indexed`, and
            that has a base.
    """
    return (
        tokens[space.token_index][0] == TokenType.array_open
        and len(space.items) > 1
        and tokens[space.items[0]][0] == TokenType.name_
        and read_name(tokens[space.items[0]][1]) in _INDEXED
    )


def check_image(
    entries: dict[str, Operand],
    data: bytes | None,
    tokens: list[RawToken],
    sizes: list[ImageSize],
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
        entries (dict[str, Operand]): The image's entries, as
            `_read_image_entries` gives them.
        data (bytes | None): Its data, as qpdf reads it, or None when
            qpdf finds no end of it.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.
        sizes (list[ImageSize]): The inline images whose size depends on the
            color space resources of their page, which this one is added to
            if it is one.

    Raises:
        UnclearImageError: When the data can end elsewhere.
    """
    if data is None or b"EI" in data:
        raise UnclearImageError
    length = _read_count(entries, tokens, "/Length")
    if length is not None and length > len(data):
        raise UnclearImageError
    image_filter = _get_first_filter(entries, tokens)
    if image_filter is None:
        _check_samples(entries, data, tokens, sizes)
    elif not _has_end(image_filter, data):
        raise UnclearImageError


def _check_samples(
    entries: dict[str, Operand],
    data: bytes,
    tokens: list[RawToken],
    sizes: list[ImageSize],
) -> None:
    """
    Checks that the data of an unfiltered inline image has all of its samples.

    An image mask and an image with an indexed color space have one color
    component. An image whose color space is a name has as many as the color
    space it names on its page, which can be a resource also when it is a
    device color space, so it is added to the images that `ContentNames`
    checks with the resources of the page.

    Args:
        entries (dict[str, Operand]): The image's entries, as
            `_read_image_entries` gives them.
        data (bytes): Its data, as qpdf reads it.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.
        sizes (list[ImageSize]): The inline images whose size depends on the
            color space resources of their page.

    Raises:
        UnclearImageError: When its size can't be read, or the data can be
            too short.
    """
    mask = entries.get("/ImageMask")
    is_mask = mask is not None and tokens[mask.token_index][1] == b"true"
    space = entries.get(ColorSpace)
    width = _read_count(entries, tokens, "/Width")
    height = _read_count(entries, tokens, "/Height")
    bits = 1 if is_mask else _read_count(entries, tokens, "/BitsPerComponent")
    if width is None or height is None or bits is None:
        raise UnclearImageError

    if is_mask or (space is not None and _is_indexed(space, tokens)):
        if len(data) < get_size(width, height, bits, 1):
            raise UnclearImageError
    elif space is not None and space.is_name:
        name = read_name(tokens[space.token_index][1])
        sizes.append(ImageSize(name, width, height, bits, len(data)))
    else:
        raise UnclearImageError


def _get_first_filter(
    entries: dict[str, Operand], tokens: list[RawToken]
) -> str | None:
    """
    Gets the first filter of an inline image, which decodes its data first.

    Args:
        entries (dict[str, Operand]): The image's entries, as
            `_read_image_entries` gives them.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.

    Returns:
        str | None: Its name, such as `/Fl`, None when the image has no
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
    return read_name(tokens[first][1]) if tokens[first][0] == TokenType.name_ else ""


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
    entries: dict[str, Operand], tokens: list[RawToken], key: str
) -> int | None:
    """
    Reads a positive integer entry of an inline image, such as its width.

    Args:
        entries (dict[str, Operand]): The image's entries, as
            `_read_image_entries` gives them.
        tokens (list[tuple[TokenType, bytes]]): The tokens of the content
            stream.
        key (str): The entry's key, such as `/Width`.

    Returns:
        int | None: The integer, or None when it isn't a positive integer.
    """
    value = entries.get(key)
    if value is None or tokens[value.token_index][0] != TokenType.integer:
        return None
    number = int(tokens[value.token_index][1])
    return number if number > 0 else None


def count_most_components(spaces: dict[str, list[object]], name: str) -> int | None:
    """
    Counts the most color components that a name can give an inline image on a page.

    Poppler looks the name up in the color space resources of the page, also
    a device color space's, and uses it as a device color space if none has
    it. A device color space is replaced by the default color space of its
    kind, such as `/DefaultRGB`, if the page has one.

    Args:
        spaces (dict[str, list[object]]): The color space resources of the
            page, by name, with every one that has each name.
        name (str): The name, such as `/CS1` or `/DeviceRGB`.

    Returns:
        int | None: The number, or None when any of them can't be counted.
    """
    found: list[object] = spaces.get(name, [])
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
    return read_name(family.unparse()) if isinstance(family, Name) else ""


def _count_components(space: object) -> int | None:
    """
    Counts the color components of a color space resource.

    Args:
        space (object): The color space, as pikepdf reads it.

    Returns:
        int | None: The number, or None when it can't be counted.
    """
    name = _get_family(space)
    if isinstance(space, Array) and len(space) > 1:
        if name == "/ICCBased" and isinstance(space[1], Stream) and N in space[1]:
            count = space[1][N]
            return count if isinstance(count, int) and count > 0 else None
        if name == "/DeviceN" and isinstance(space[1], Array):
            return len(space[1])
    return _COMPONENTS.get(name)


def get_size(width: int, height: int, bits: int, components: int) -> int:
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
