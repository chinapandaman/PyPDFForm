"""
Module related to adding watermarks to a PDF.

This module provides functionalities to add watermarks to existing PDF documents.
It supports drawing text, lines, and images as watermarks.
The module also includes functions to merge these watermarks with the original PDF content
and to copy specific widgets from the watermarks to the original PDF.
"""

from collections import defaultdict
from collections.abc import Callable

from pypdf.generic import DictionaryObject

from ..backends.pypdf.adapter import (
    edit_pdf,
    read_pdf,
    write_pdf,
)
from ..backends.pypdf.drawing import drawing_size, merge_overlay
from ..backends.reportlab.drawing import draw_page
from ..pdf.copying.clone import ClonePlan
from ..pdf.copying.documents import append_annotations, map_page_references
from ..pdf.copying.sources import SourceCopies
from ..pdf.fields.keys import get_widget_key


def create_watermarks_and_draw(
    pdf: bytes, to_draw: list[dict], font_mapping: dict[str, str] | None = None
) -> list[bytes]:
    """
    Creates a watermark PDF for each page of the input PDF based on the drawing instructions.

    This function reads the input PDF to determine page sizes, then uses ReportLab
    to create a separate, single-page PDF (a watermark) for each page that has
    drawing instructions. The returned list is aligned to the input PDF page
    count; pages without drawing instructions contain ``b""``.

    Args:
        pdf (bytes): The original PDF file as a byte stream.
        to_draw (list[dict]): A list of drawing instructions, where each dictionary
            must contain a "page_number" key (1-based) and a "type" key
            ("image", "text", "line", "rect", "circle", or "ellipse") along
            with type-specific parameters.
        font_mapping (dict[str, str] | None): A dictionary mapping original font names
            to temporary unique font names used by ReportLab.

    Returns:
        list[bytes]: A list of watermark PDF byte streams. An empty byte string (b"")
            is used for pages without any drawing instructions.
    """
    page_to_to_draw = defaultdict(list)
    for each in to_draw:
        page_to_to_draw[each["page_number"]].append(each)

    pdf_file = read_pdf(pdf)
    page_count = len(pdf_file.pages)
    result = [b""] * page_count
    font_mapping = font_mapping or {}

    for page_num in range(1, page_count + 1):
        elements = page_to_to_draw.get(page_num, [])
        if not elements:
            continue

        page = pdf_file.pages[page_num - 1]
        size = drawing_size(page)
        result[page_num - 1] = draw_page(size, elements, font_mapping)

    return result


def merge_watermarks_with_pdf(
    pdf: bytes,
    watermarks: list[bytes],
) -> bytes:
    """
    Merges the generated watermarks with the original PDF content.

    This function takes a PDF file and a list of page-aligned watermarks as
    input. Each non-empty watermark stream is read as a single-page PDF and
    merged into the corresponding output page.

    Args:
        pdf (bytes): The PDF file as a byte stream.
        watermarks (list[bytes]): A list of byte streams, where each element represents the
            watermark for a specific page.

    Returns:
        bytes: A byte stream representing the merged PDF with watermarks applied.
    """
    output = edit_pdf(pdf)

    for i, page in enumerate(output.pages):
        if watermarks[i]:
            merge_overlay(page, watermarks[i])

    return write_pdf(output)


def _select_widgets(keys: set[str]) -> Callable[[DictionaryObject], bool]:
    """
    Builds the annotation filter for the widget keys to copy.

    Args:
        keys (set[str]): Keys of widgets to clone.

    Returns:
        Callable[[DictionaryObject], bool]: A filter accepting annotations
            whose short widget key is in `keys`.
    """
    return lambda annot: get_widget_key(annot, False) in keys


def copy_watermark_widgets(
    pdf: bytes,
    watermarks: list[bytes],
    keys: list[str],
) -> bytes:
    """
    Copies specific widgets from the watermarks to the original PDF.

    This function selectively copies widgets (e.g., form fields) from a list of
    watermark PDFs, where each element corresponds to a page in the original
    PDF. Widgets are cloned with `append_annotations`, so their page
    references, including `/P`, point at the original PDF's pages rather than
    copying the watermark pages.

    Args:
        pdf (bytes): The original PDF file as a byte stream.
        watermarks (list[bytes]): A list of PDF byte streams, one per page.
        keys (list[str]): A list of widget keys to copy.

    Returns:
        bytes: The modified PDF byte stream with copied widgets.

    Raises:
        ValueError: If a copied widget refers to content of a watermark page
            that has no output page.
    """
    pdf_writer = edit_pdf(pdf)

    select = _select_widgets(set(keys))
    for index, stream in enumerate(watermarks):
        if not stream:
            continue
        reader = read_pdf(stream)
        targets = list(pdf_writer.pages[index : index + 1]) * len(reader.pages)
        plan = ClonePlan(
            SourceCopies(reader),
            pdf_writer,
            map_page_references(reader.pages, targets),
            select,
        )
        append_annotations(plan, targets)

    return write_pdf(pdf_writer)
