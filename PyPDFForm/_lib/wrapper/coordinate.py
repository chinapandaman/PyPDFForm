"""
Draw a coordinate grid on the pages of a `PdfWrapper`, as the Generate a
coordinate grid view section of the PDF coordinate system page describes.
"""

from __future__ import annotations

from typing import Self

from ..core.rules.properties import Number
from ..core.rules.sequences import Color
from ..operations.coordinate import check_coordinate_grid, generate_coordinate_grid
from .core import WrapperCore


class CoordinateMethods(WrapperCore):
    """The method that draws a coordinate grid."""

    def generate_coordinate_grid(
        self, color: tuple[float, float, float] = (1, 0, 0), margin: float = 100
    ) -> Self:
        """
        Generates a coordinate grid on the PDF, useful for debugging layout issues.

        The grid is drawn as page watermarks merged into the page content.
        Annotations, including widgets, keep their objects, so references to
        them, such as the AcroForm field tree, are unchanged. Registered fonts
        stay in the AcroForm resources and are not embedded again.

        Args:
            color (tuple[float, float, float]): The color of the grid lines, specified as an RGB
                tuple (default: red).
            margin (float): The margin around the grid, in points (default: 100).

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If the color isn't three numbers from 0 to 1,
                the margin isn't a number greater than 0, or the margin is so
                small that the grid would have more than 100,000 coordinate
                labels on the PDF, or more content stream tokens on a page
                than pypdf parses. The error is also a `TypeError` for a value
                of the wrong type and a `ValueError` otherwise.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot draw a coordinate grid")
        color = Color().check(color, "generate_coordinate_grid argument 'color'")
        subject = "generate_coordinate_grid argument 'margin'"
        Number(exclusive_minimum=0).check(margin, subject)
        check_coordinate_grid(self._stream, margin, subject)
        with self._restore_on_failure():
            self._stream = generate_coordinate_grid(self._stream, color, margin)

        return self
