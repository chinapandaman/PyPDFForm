"""Page geometry, content parsing limits and resource reuse for pypdf overlays."""

from typing import Any, cast

from pypdf import PageObject, get_configuration
from pypdf.generic import DictionaryObject, IndirectObject

from ...core.pdf_names import BaseFont, Font, FontDescriptor, Resources
from .adapter import (
    get_content_digest,
    get_dictionary,
    get_entry,
    read_pdf,
    reading_pdf,
)

_DEFAULT_STREAM_PARSING_BUDGET = 2_000_000
"""The most tokens pypdf 7 parses in a content stream, for pypdf versions without such a limit."""


def drawing_size(page: PageObject) -> tuple[float, float]:
    """Keep the drawing origin at (0, 0) even for a shifted media box."""
    return float(page.mediabox[2]), float(page.mediabox[3])


@reading_pdf()
def merge_overlay(page: PageObject, data: bytes) -> None:
    """Merge the first page of a disposable drawing into the destination page."""
    watermark = read_pdf(data)
    if watermark.pages:
        overlay = watermark.pages[0]
        _reuse_page_fonts(page, overlay)
        page.merge_page(overlay)


def _reuse_page_fonts(page: DictionaryObject, watermark: DictionaryObject) -> None:
    """Give pypdf the destination reference when merging an identical font.

    merge_page tries the original name, then its numbered alternatives until
    the first free name. A matching reference makes it reuse that name and
    rewrite the incoming content without cloning the font again.
    """
    resources = get_dictionary(page, Resources)
    fonts = get_dictionary(resources, Font) if resources is not None else None
    if not fonts:
        return
    overlay = cast("DictionaryObject", watermark[Resources])
    incoming = get_dictionary(overlay, Font)
    # Leave standard-font-only drawings and coordinate grids unchanged.
    if not incoming or not any(
        FontDescriptor in cast("DictionaryObject", incoming[name]) for name in incoming
    ):
        return
    for name in incoming:
        _reuse_font(fonts, incoming, name)


def _reuse_font(fonts: DictionaryObject, incoming: DictionaryObject, name: str) -> None:
    """Give an incoming font the reference of an identical destination font.

    The names merge_page tries are checked in its order, and the first
    identical font is reused.

    Args:
        fonts (DictionaryObject): The destination page's fonts.
        incoming (DictionaryObject): The drawing's fonts, changed in place.
        name (str): The name of the incoming font.
    """
    # Avoid hashing an unrelated font file for every page that shares it.
    base_font = get_entry(cast("DictionaryObject", incoming[name]), BaseFont)
    incoming_digest = None
    candidate = name
    suffix = 0
    while candidate in fonts:
        ref = fonts.raw_get(candidate)
        existing = ref.get_object() if isinstance(ref, IndirectObject) else None
        if (
            isinstance(existing, DictionaryObject)
            and get_entry(existing, BaseFont) == base_font
        ):
            # ReportLab can give different glyph subsets the same name.
            if incoming_digest is None:
                incoming_digest = get_content_digest(incoming.raw_get(name))
            if get_content_digest(ref) == incoming_digest:
                incoming[name] = ref
                return
        candidate = f"{name}-{suffix}"
        suffix += 1


def get_parsing_budget() -> int:
    """
    Gets the most tokens pypdf parses in a content stream.

    Callers can change it through pypdf's configuration. pypdf versions
    without such a limit get the default of pypdf 7, so every supported
    version accepts the same grids.

    Returns:
        int: The budget, such as 2,000,000.
    """
    return getattr(
        get_configuration(),
        "stream_parsing_work_maximum_count",
        _DEFAULT_STREAM_PARSING_BUDGET,
    )


def _operand_tokens(value: Any) -> int:
    """
    Counts the tokens pypdf counts inside a content stream operand.

    pypdf counts each element of an array and two for each entry of a
    dictionary, at every depth, and nothing for other objects.

    Args:
        value (Any): The operand, or an element or value inside one.

    Returns:
        int: The tokens counted inside it.
    """
    if isinstance(value, list):
        return sum(1 + _operand_tokens(each) for each in value)
    if isinstance(value, dict):
        return sum(2 + _operand_tokens(each) for each in value.values())
    return 0


@reading_pdf()
def count_content_tokens(page: PageObject) -> int:
    """
    Counts the tokens pypdf counts when it parses a page's content.

    pypdf counts one for each operator and each operand, with the tokens
    inside the operand, and two for each inline image and each entry of its
    settings. The content is parsed with pypdf's own limit, so content that
    pypdf can't parse raises its error.

    Args:
        page (PageObject): The page.

    Returns:
        int: The tokens, 0 for a page without content.
    """
    contents = page.get_contents()
    if contents is None:
        return 0

    total = 0
    for operands, operator in contents.operations:
        if operator == b"INLINE IMAGE":
            settings = operands["settings"].values()
            total += 2 + sum(2 + _operand_tokens(each) for each in settings)
        else:
            total += 1 + sum(1 + _operand_tokens(each) for each in operands)
    return total
