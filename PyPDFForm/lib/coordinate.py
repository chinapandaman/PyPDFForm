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

from pypdf import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth

from .constants import COORDINATE_GRID_FONT_SIZE_MARGIN_RATIO, DEFAULT_FONT
from .middleware.text import Text
from .watermark import create_watermarks_and_draw, merge_watermarks_with_pdf


def _grid_steps(length: float, margin: float) -> float:
    """
    Counts the grid lines across one side of a page.

    A line is drawn at each whole multiple of the margin that is less than
    the side's length, as computed: a multiple that rounds onto the edge,
    such as 240 times 2.55 on a side of 612, isn't drawn. Both `count_coordinate_labels` and
    `generate_coordinate_grid` count the lines here, so the grid drawn has
    the lines and labels that were counted.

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
            `count_coordinate_labels` accepted it.

    Returns:
        list: The positions, as many as `_grid_steps` counts.
    """
    return [step * margin for step in range(1, int(_grid_steps(length, margin)) + 1)]


def count_coordinate_labels(pdf: bytes, margin: float) -> float:
    """
    Counts the coordinate labels a grid with a margin draws on a PDF.

    A label is drawn where each vertical line crosses each horizontal line.
    A page narrower or shorter than the margin counts as one column or row,
    so the count also bounds the lines drawn on such a page.

    Args:
        pdf (bytes): The PDF as bytes.
        margin (float): The grid margin, in points, greater than 0.

    Returns:
        float: The number of labels, or infinity when the margin is too small
            for the count to be computed.
    """
    return sum(
        max(_grid_steps(float(page.mediabox[2]), margin), 1)
        * max(_grid_steps(float(page.mediabox[3]), margin), 1)
        for page in PdfReader(BytesIO(pdf)).pages
    )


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
