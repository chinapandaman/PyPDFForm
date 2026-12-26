"""
Module for generating coordinate grids on PDFs.

This module provides functionality to generate coordinate grids on existing PDF documents.
It allows developers to visualize the coordinate system of each page in a PDF, which can be helpful
for debugging and precisely positioning elements when filling or drawing on PDF forms.
"""

from math import ceil, isfinite

from ..backends.pypdf.adapter import read_pdf
from ..backends.pypdf.drawing import (
    count_content_tokens,
    drawing_size,
    get_parsing_budget,
)
from ..backends.reportlab.fonts import text_width
from ..core.constants import DEFAULT_FONT, DEFAULT_FONT_SIZE
from ..core.errors import InvalidInputValueError
from ..model.widgets.text import Text
from .draw import create_watermarks_and_draw, merge_watermarks_with_pdf

_COORDINATE_GRID_FONT_SIZE_MARGIN_RATIO = DEFAULT_FONT_SIZE / 100
_COORDINATE_GRID_MAX_LABELS = 100_000
"""The most coordinate labels a grid may draw on a PDF, which bounds its time and memory."""
_COORDINATE_GRID_TOKENS_PER_LABEL = 23
_COORDINATE_GRID_TOKENS_PER_LINE = 12
# with the 11 tokens pypdf adds when it merges a grid into a page: a clipping
# path and q and Q around the page's content and around the grid
_COORDINATE_GRID_TOKENS_PER_PAGE = 25
"""Counts of content stream tokens for grid labels, lines and pages after pypdf merges the grid."""


def _grid_steps(length: float, margin: float) -> int | float:
    """
    Counts the grid lines across one side of a page.

    A line is drawn at each whole multiple of the margin that is less than
    the side's length, as computed: a multiple that rounds onto the edge,
    such as 240 times 2.55 on a side of 612, isn't drawn. Both
    `check_coordinate_grid` and `generate_coordinate_grid` count the lines
    here, so the grid drawn has the lines and labels that were checked.

    Args:
        length (float): The length of the side, in points.
        margin (float): The grid margin, in points, greater than 0.

    Returns:
        int | float: The number of lines, or infinity when the margin is too
            small for the count to be computed.
    """
    ratio = length / margin
    if not isfinite(ratio):
        return ratio

    steps = max(ceil(ratio) - 1, 0)
    # the last multiple can round onto the edge, such as 240 * 2.55 == 612
    if steps and steps * margin >= length:
        steps -= 1
    return steps


def _grid_positions(length: float, margin: float) -> list:
    """
    Gives the positions of the grid lines across one side of a page.

    Each position is a whole multiple of the margin, computed by one
    multiplication rather than by adding the margin repeatedly, so rounding
    doesn't accumulate.

    Args:
        length (float): The length of the side, in points.
        margin (float): The grid margin, in points, small enough that
            `check_coordinate_grid` accepted it.

    Returns:
        list: The positions, as many as `_grid_steps` counts.
    """
    return [step * margin for step in range(1, int(_grid_steps(length, margin)) + 1)]


def check_coordinate_grid(pdf: bytes, margin: float, subject: str) -> None:
    """
    Checks that a grid with a margin can be drawn on a PDF, before it is built.

    A label is drawn where each vertical line crosses each horizontal line.
    The grid may have at most `_COORDINATE_GRID_MAX_LABELS` labels on the PDF,
    which bounds its time and memory; for this count, a page narrower or
    shorter than the margin counts as one column or row, so it also bounds
    the lines drawn on such a page. The grid is merged into each page's
    content, which pypdf parses when it reads the page, so each page's
    content with its grid may have at most as many content stream tokens as
    `get_parsing_budget` gives: the page's content as `count_content_tokens`
    counts it, and the grid counted from its labels and lines. A page that
    gets no grid, narrower and shorter than the margin, isn't changed, so it
    isn't checked.

    Args:
        pdf (bytes): The PDF as bytes.
        margin (float): The grid margin, in points, greater than 0.
        subject (str): What the margin is, for errors.

    Raises:
        InvalidInputError: If the grid has too many labels, or a page's
            content with its grid too many tokens. It is also a `ValueError`.
    """
    pages = read_pdf(pdf).pages
    steps = [
        (_grid_steps(width, margin), _grid_steps(height, margin))
        for width, height in map(drawing_size, pages)
    ]

    labels = sum(max(columns, 1) * max(rows, 1) for columns, rows in steps)
    if labels > _COORDINATE_GRID_MAX_LABELS:
        msg = (
            f"{subject} must give at most {_COORDINATE_GRID_MAX_LABELS:,} "
            f"coordinate labels on this PDF, not {labels:,}."
        )
        raise InvalidInputValueError(msg)

    # every count is finite here, since the labels are
    budget = get_parsing_budget()
    for page_number, (page, (columns, rows)) in enumerate(
        zip(pages, steps, strict=True), 1
    ):
        # a page narrower and shorter than the margin gets no grid, so it is
        # left as it is
        if not columns and not rows:
            continue
        tokens = (
            count_content_tokens(page)
            + _COORDINATE_GRID_TOKENS_PER_LABEL * columns * rows
            + _COORDINATE_GRID_TOKENS_PER_LINE * (columns + rows)
            + _COORDINATE_GRID_TOKENS_PER_PAGE
        )
        if tokens > budget:
            msg = (
                f"{subject} must give at most {budget:,} content stream tokens "
                "on each page with the page's content, the most pypdf parses, "
                f"not {tokens:,} on page {page_number}."
            )
            raise InvalidInputValueError(msg)


def generate_coordinate_grid(
    pdf: bytes, color: tuple[float, float, float], margin: float
) -> bytes:
    """
    Generates a coordinate grid overlay on a PDF document.

    This function takes a PDF file as bytes, along with a color and margin, and generates
    a coordinate grid on each page of the PDF. The grid consists of lines and text indicating
    the X and Y coordinates. This can be useful for visualizing the layout and positioning
    elements on the PDF.

    Args:
        pdf (bytes): The PDF file as bytes.
        color (tuple[float, float, float]): The color of the grid lines and text as a tuple of
            RGB values (0.0-1.0). For example, (0.0, 0.0, 0.0) represents black.
        margin (float): The margin between the grid lines and the edge of the page, in points.
                        This value determines the spacing of the grid.

    Returns:
        bytes: The PDF file with the coordinate grid overlay as bytes.
    """
    pdf_file = read_pdf(pdf)
    lines_by_page = {}
    texts_by_page = {}

    for i, page in enumerate(pdf_file.pages):
        lines_by_page[i + 1] = []
        texts_by_page[i + 1] = []
        width, height = drawing_size(page)
        columns = _grid_positions(width, margin)
        rows = _grid_positions(height, margin)

        for x in columns:
            lines_by_page[i + 1].append(
                {
                    "src_x": x,
                    "src_y": 0,
                    "dest_x": x,
                    "dest_y": height,
                    "color": color,
                }
            )

        for y in rows:
            lines_by_page[i + 1].append(
                {
                    "src_x": 0,
                    "src_y": y,
                    "dest_x": width,
                    "dest_y": y,
                    "color": color,
                }
            )

        for x in columns:
            for y in rows:
                value = f"({x}, {y})"
                font_size = margin * _COORDINATE_GRID_FONT_SIZE_MARGIN_RATIO
                text = Text("new_coordinate", value)
                text.font = DEFAULT_FONT
                text.font_size = font_size
                text.font_color = color
                texts_by_page[i + 1].append(
                    {
                        "widget": text,
                        "x": x - text_width(value, DEFAULT_FONT, font_size),
                        "y": y - font_size,
                    }
                )

    to_draw = []

    for page, lines in lines_by_page.items():
        to_draw.extend(
            [{"page_number": page, "type": "line", **line} for line in lines]
        )
    for page, texts in texts_by_page.items():
        to_draw.extend(
            [{"page_number": page, "type": "text", **text} for text in texts]
        )

    return merge_watermarks_with_pdf(pdf, create_watermarks_and_draw(pdf, to_draw))
