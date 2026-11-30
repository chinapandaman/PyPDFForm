# -*- coding: utf-8 -*-
"""
Module for generating coordinate grids on PDFs.

This module provides functionality to generate coordinate grids on existing PDF documents.
It allows developers to visualize the coordinate system of each page in a PDF, which can be helpful
for debugging and precisely positioning elements when filling or drawing on PDF forms.
"""

from io import BytesIO
from math import ceil, isfinite
from typing import Tuple

from pypdf import PdfReader, get_configuration
from reportlab.pdfbase.pdfmetrics import stringWidth

from .constants import (
    COORDINATE_GRID_FONT_SIZE_MARGIN_RATIO,
    COORDINATE_GRID_MAX_LABELS,
    COORDINATE_GRID_TOKENS_PER_LABEL,
    COORDINATE_GRID_TOKENS_PER_LINE,
    COORDINATE_GRID_TOKENS_PER_PAGE,
    DEFAULT_FONT,
    DEFAULT_STREAM_PARSING_BUDGET,
)
from .errors import InvalidInputValueError
from .middleware.text import Text
from .watermark import create_watermarks_and_draw, merge_watermarks_with_pdf


def _grid_steps(length: float, margin: float) -> float:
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
        float: The number of lines, or infinity when the margin is too small
            for the count to be computed.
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
        DEFAULT_STREAM_PARSING_BUDGET,
    )


def check_coordinate_grid(pdf: bytes, margin: float, subject: str) -> None:
    """
    Checks that a grid with a margin can be drawn on a PDF, before it is built.

    A label is drawn where each vertical line crosses each horizontal line.
    The grid may have at most `COORDINATE_GRID_MAX_LABELS` labels on the PDF,
    which bounds its time and memory; for this count, a page narrower or
    shorter than the margin counts as one column or row, so it also bounds
    the lines drawn on such a page. Merging a page's grid into the page makes
    pypdf parse it, so the grid of each page may have at most as many content
    stream tokens as `get_parsing_budget` gives, counted from its labels and
    lines.

    Args:
        pdf (bytes): The PDF as bytes.
        margin (float): The grid margin, in points, greater than 0.
        subject (str): What the margin is, for errors.

    Raises:
        InvalidInputError: If the grid has too many labels, or a page's grid
            too many tokens. It is also a `ValueError`.
    """
    steps = [
        (
            _grid_steps(float(page.mediabox[2]), margin),
            _grid_steps(float(page.mediabox[3]), margin),
        )
        for page in PdfReader(BytesIO(pdf)).pages
    ]

    labels = sum(max(columns, 1) * max(rows, 1) for columns, rows in steps)
    if labels > COORDINATE_GRID_MAX_LABELS:
        msg = (
            f"{subject} must give at most {COORDINATE_GRID_MAX_LABELS:,} "
            f"coordinate labels on this PDF, not {labels:,}."
        )
        raise InvalidInputValueError(msg)

    # every count is finite here, since the labels are
    budget = get_parsing_budget()
    for page_number, (columns, rows) in enumerate(steps, 1):
        tokens = (
            COORDINATE_GRID_TOKENS_PER_LABEL * columns * rows
            + COORDINATE_GRID_TOKENS_PER_LINE * (columns + rows)
            + COORDINATE_GRID_TOKENS_PER_PAGE
        )
        if tokens > budget:
            msg = (
                f"{subject} must give at most {budget:,} content stream tokens "
                f"on each page, the most pypdf parses, not {tokens:,} on page "
                f"{page_number}."
            )
            raise InvalidInputValueError(msg)


def generate_coordinate_grid(
    pdf: bytes, color: Tuple[float, float, float], margin: float
) -> bytes:
    """
    Generates a coordinate grid overlay on a PDF document.

    This function takes a PDF file as bytes, along with a color and margin, and generates
    a coordinate grid on each page of the PDF. The grid consists of lines and text indicating
    the X and Y coordinates. This can be useful for visualizing the layout and positioning
    elements on the PDF.

    Args:
        pdf (bytes): The PDF file as bytes.
        color (Tuple[float, float, float]): The color of the grid lines and text as a tuple of RGB values (0.0-1.0).
                                            For example, (0.0, 0.0, 0.0) represents black.
        margin (float): The margin between the grid lines and the edge of the page, in points.
                        This value determines the spacing of the grid.

    Returns:
        bytes: The PDF file with the coordinate grid overlay as bytes.
    """
    pdf_file = PdfReader(BytesIO(pdf))
    lines_by_page = {}
    texts_by_page = {}

    for i, page in enumerate(pdf_file.pages):
        lines_by_page[i + 1] = []
        texts_by_page[i + 1] = []
        width = float(page.mediabox[2])
        height = float(page.mediabox[3])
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
                font_size = margin * COORDINATE_GRID_FONT_SIZE_MARGIN_RATIO
                text = Text("new_coordinate", value)
                text.font = DEFAULT_FONT
                text.font_size = font_size
                text.font_color = color
                texts_by_page[i + 1].append(
                    {
                        "widget": text,
                        "x": x - stringWidth(value, DEFAULT_FONT, font_size),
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
