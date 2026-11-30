# -*- coding: utf-8 -*-
# pylint: disable=R0801
"""
Contains the RawImage class, which represents an image that can be drawn
directly onto a PDF page at a specified position and size.
"""

from os import PathLike
from typing import Any, BinaryIO

from ..adapter import fp_or_f_obj_or_stream_to_stream
from ..errors import InvalidInputError, InvalidInputTypeError, translating
from ..image import get_image_dimensions, rotate_image
from ..middleware.rules import Arguments, BinarySource, Integer, Number


class RawImage(Arguments):
    """
    Represents an image object intended for direct drawing onto a specific page
    of a PDF document at specified coordinates, size, and rotation.

    This class handles converting various input types for the image (file path, bytes,
    or stream) into a standardized stream format, applying rotation if necessary.
    """

    ARGUMENT_RULES = {
        "image": BinarySource(),
        "page_number": Integer(minimum=1),
        "x": Number(),
        "y": Number(),
        "width": Number(minimum=0),
        "height": Number(minimum=0),
        "rotation": Number(),
    }

    def __init__(
        self,
        image: bytes | str | PathLike | BinaryIO,
        page_number: int,
        x: float,
        y: float,
        width: float,
        height: float,
        rotation: float = 0,
    ) -> None:
        """
        Initializes a raw image object for drawing.

        Args:
            image: The image source, which can be a path (str or PathLike), raw bytes (bytes),
                   or a file stream (BinaryIO). A missing path raises when the image is drawn.
            page_number: The 1-based index of the page where the image should be drawn.
            x: The x-coordinate (horizontal position) of the bottom-left corner of the image.
            y: The y-coordinate (vertical position) of the bottom-left corner of the image.
            width: The desired width of the image when drawn on the PDF.
            height: The desired height of the image when drawn on the PDF.
            rotation: The rotation angle in degrees (defaults to 0, no rotation).
        """
        super().__init__()

        self.image = image
        self.page_number = page_number
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.rotation = rotation

    def check_arguments(self, index: int, page_count: int) -> Any:
        """
        Checks every argument and reads the image into the checked copy.

        A path is read here, so one that can't be opened fails before `draw`
        changes anything, and so is an object with a `read` method, which must
        give bytes, not text, such as from a file opened in binary mode. The
        data is opened as an image here too, so data that isn't an image
        fails before anything is drawn.

        Args:
            index (int): The position of the image among the elements given
                to `draw`.
            page_count (int): The number of pages of the PDF.

        Returns:
            Any: The checked copy, whose `image` is the image's bytes.

        Raises:
            InvalidInputError: If an argument isn't allowed, or reading the
                image doesn't give bytes, which is also a `TypeError`. If the
                image path can't be opened, such as `FileNotFoundError`, or
                the data isn't an image, such as PIL's
                `UnidentifiedImageError`, it is also that `OSError`, which is
                its cause.
        """
        checked = super().check_arguments(index, page_count)
        subject = f"{self.describe(index)} argument 'image'"
        with translating(InvalidInputError, subject):
            data = fp_or_f_obj_or_stream_to_stream(checked.image)
            if not isinstance(data, bytes):
                msg = f"{subject} must give bytes when read, not {type(data).__name__}."
                raise InvalidInputTypeError(msg)
            get_image_dimensions(data)
        checked.image = data

        return checked

    @property
    def to_draw(self) -> dict:
        """
        Converts the raw image object into a dictionary format ready for drawing.

        The image is converted to bytes and rotated if necessary before being
        included in the dictionary consumed by the watermark drawing helpers.

        Returns:
            A dictionary containing drawing parameters: page number, object type ("image"),
            the image stream (BinaryIO), coordinates (x, y), and dimensions (width, height).
        """
        image = fp_or_f_obj_or_stream_to_stream(self.image)
        if self.rotation:
            image = rotate_image(image, self.rotation)

        return {
            "page_number": self.page_number,
            "type": "image",
            "stream": image,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }
