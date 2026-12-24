# -*- coding: utf-8 -*-
"""
This module provides functionalities for handling images within PyPDFForm.

It includes functions for rotating images, retrieving image dimensions, and
calculating the resolutions for drawing an image on a PDF page, taking into
account whether to preserve the aspect ratio.
"""

from io import BytesIO
from typing import Tuple

from PIL import Image

from .cache import cached
from .constants import Rect


@cached
def rotate_image(image_stream: bytes, rotation: float | int) -> bytes:
    """
    Rotates an image by a specified angle in degrees.

    This function takes an image stream as bytes and rotates it using the PIL library.
    The rotation is performed around the center of the image, and the expand=True
    parameter ensures that the entire rotated image is visible, even if it extends
    beyond the original image boundaries.

    Args:
        image_stream (bytes): The image data as bytes.
        rotation (float | int): The rotation angle in degrees. Positive values
            rotate the image counterclockwise, while negative values rotate it clockwise.

    Returns:
        bytes: The rotated image data as bytes.
    """
    buff = BytesIO(image_stream)
    image = Image.open(buff)

    rotated_buff = BytesIO()
    image.rotate(rotation, expand=True).save(rotated_buff, format=image.format)
    rotated_buff.seek(0)

    result = rotated_buff.read()

    buff.close()
    rotated_buff.close()

    return result


def get_image_dimensions(image_stream: bytes) -> Tuple[float, float]:
    """
    Retrieves the width and height of an image from its byte stream.

    This function uses the PIL library to open the image from the provided byte
    stream and returns its dimensions (width and height) as a tuple of floats.
    The image is decoded too, so data that isn't a complete image, such as a
    truncated file whose header gives valid dimensions, fails here rather
    than when the image is drawn.

    Args:
        image_stream (bytes): The image data as bytes.

    Returns:
        Tuple[float, float]: The width and height of the image in pixels.

    Raises:
        OSError: If the data isn't a complete image, such as PIL's
            `UnidentifiedImageError`, or `OSError` for a truncated image.
    """
    with Image.open(BytesIO(image_stream)) as image:
        image.load()
        return image.size


def add_alpha_channel(image_stream: bytes) -> bytes:
    """
    Gives an image that marks transparent pixels without an alpha channel one.

    A PNG can mark a color, or palette entries, as transparent (`tRNS`)
    without an alpha channel. ReportLab's automatic masking ignores a
    transparent color, so such an image is converted to RGBA and saved as a
    PNG, which ReportLab draws with a soft mask. Other images are returned
    unchanged.

    Args:
        image_stream (bytes): The image data as bytes.

    Returns:
        bytes: The image with an alpha channel, or the image data itself.
    """
    with Image.open(BytesIO(image_stream)) as image:
        if "transparency" not in image.info or "A" in image.getbands():
            return image_stream
        with BytesIO() as buffer:
            image.convert("RGBA").save(buffer, format="PNG")
            return buffer.getvalue()


def get_draw_image_resolutions(
    widget: dict,
    preserve_aspect_ratio: bool,
    image_width: float,
    image_height: float,
) -> Tuple[float, float, float, float]:
    """
    Calculates the position and dimensions for drawing an image on a PDF page.

    This function determines the x, y coordinates, width, and height for drawing an
    image within a specified widget rectangle on a PDF page. When aspect ratio
    preservation is enabled, the image is scaled to fit inside the field and
    centered within the original rectangle. Otherwise, the image is stretched to
    the full field bounds and the source image dimensions are ignored.

    Args:
        widget (dict): A dictionary containing the widget's rectangle coordinates
            (x1, y1, x2, y2) under the key "Rect".
        preserve_aspect_ratio (bool): Whether to preserve the aspect ratio of the image.
            If True, the image will be scaled to fit within the widget area while
            maintaining its original aspect ratio.
        image_width (float): The width of the image in pixels.
        image_height (float): The height of the image in pixels.

    Returns:
        Tuple[float, float, float, float]: A tuple containing the x, y coordinates,
            width, and height of the image to be drawn on the PDF page.
    """
    x = float(widget[Rect][0])
    y = float(widget[Rect][1])
    width = abs(float(widget[Rect][0]) - float(widget[Rect][2]))
    height = abs(float(widget[Rect][1]) - float(widget[Rect][3]))

    if preserve_aspect_ratio:
        ratio = max(image_width / width, image_height / height)

        new_width = image_width / ratio
        new_height = image_height / ratio

        x += abs(new_width - width) / 2
        y += abs(new_height - height) / 2

        width = new_width
        height = new_height

    return x, y, width, height
