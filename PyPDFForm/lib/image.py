# -*- coding: utf-8 -*-
"""
This module provides functionalities for handling images within PyPDFForm.

It includes functions for rotating images, retrieving image dimensions, and
calculating the resolutions for drawing an image on a PDF page, taking into
account whether to preserve the aspect ratio.
"""

import struct
from functools import reduce
from io import BytesIO
from typing import List, Tuple

from PIL import Image, ImageChops

from .cache import cached
from .constants import Rect

# the signature that starts a PNG, before its chunks
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@cached
def rotate_image(image_stream: bytes, rotation: float | int) -> bytes:
    """
    Rotates an image by a specified angle in degrees.

    This function takes an image stream as bytes and rotates it using the PIL library.
    The rotation is performed around the center of the image, and the expand=True
    parameter ensures that the entire rotated image is visible, even if it extends
    beyond the original image boundaries.

    An image that marks transparent pixels without an alpha channel is given
    one first, as `add_alpha_channel` describes, and saved as a PNG. Pillow
    reduces a PNG's samples to 8 bits when it reads them but keeps its
    transparent color, so the rotated PNG it saves would otherwise mark other
    pixels transparent.

    Args:
        image_stream (bytes): The image data as bytes.
        rotation (float | int): The rotation angle in degrees. Positive values
            rotate the image counterclockwise, while negative values rotate it clockwise.

    Returns:
        bytes: The rotated image data as bytes.
    """
    rgba = add_alpha_channel(image_stream)
    buff = BytesIO(image_stream)
    image = Image.open(buff)

    rotated_buff = BytesIO()
    if rgba is None:
        image.rotate(rotation, expand=True).save(rotated_buff, format=image.format)
    else:
        rgba.rotate(rotation, expand=True).save(rotated_buff, format="PNG")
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


def add_alpha_channel(image_stream: bytes) -> Image.Image | None:
    """
    Gives an image that marks transparent pixels without an alpha channel one.

    A grayscale or RGB PNG can mark a color as transparent (`tRNS`) without
    an alpha channel. ReportLab's automatic masking ignores a transparent
    color, so such an image is converted to RGBA, which ReportLab draws with
    a soft mask. The color is matched at the PNG's own bit depth, as
    `_get_color_key_alpha` describes. Another image that marks transparent
    pixels without an alpha channel, such as a GIF, is converted as Pillow
    reads it, except a palette PNG, whose transparent entries ReportLab masks
    itself. Other images need no conversion.

    Args:
        image_stream (bytes): The image data as bytes.

    Returns:
        Image.Image | None: The image with an alpha channel, or None for an
            image that needs no conversion.
    """
    with Image.open(BytesIO(image_stream)) as image:
        is_png = image.format == "PNG"
        if (
            "transparency" not in image.info
            or "A" in image.getbands()
            or (is_png and image.mode == "P")
        ):
            return None
        rgba = image.convert("RGBA")
        if is_png:
            rgba.putalpha(_get_color_key_alpha(image_stream, image))
        return rgba


def _get_color_key_alpha(image_stream: bytes, image: Image.Image) -> Image.Image:
    """
    Finds the pixels of a grayscale or RGB PNG that have its transparent color.

    Pillow reduces a PNG's samples to 8 bits before it compares them with the
    transparent color, which it doesn't reduce, so a 16-bit PNG, or one with
    fewer than 8 bits a sample, gets the wrong pixels. Instead, a 16-bit
    PNG's image data is decoded twice, into the high and the low byte of each
    sample, and each byte is compared with the same byte of the color; a
    sample of fewer bits keeps its value apart from others when Pillow
    scales it to 8 bits, so the color is scaled the same way.

    Args:
        image_stream (bytes): The PNG.
        image (Image.Image): The PNG, as Pillow opened it.

    Returns:
        Image.Image: The alpha channel, an 8-bit grayscale image that is 0
            for each pixel of the transparent color and 255 for the others.
    """
    depth, interlace, key, data = _read_png(image_stream)
    mode = "RGB" if len(key) == 3 else "L"
    if depth == 16:
        low = "RGB;16L" if mode == "RGB" else "L;16"
        planes = [
            (
                Image.frombytes(mode, image.size, data, "zip", raw, interlace),
                [each >> shift & 0xFF for each in key],
            )
            for raw, shift in ((f"{mode};16B", 8), (low, 0))
        ]
    else:
        scale = 0xFF // ((1 << depth) - 1)
        planes = [(image.convert(mode), [each * scale for each in key])]
    # for each byte of each sample, 255 for each pixel whose byte isn't the
    # color's; a pixel is opaque if any of its bytes isn't
    others = [
        band.point([0 if each == value else 0xFF for each in range(256)])
        for plane, values in planes
        for band, value in zip(plane.split(), values, strict=True)
    ]
    return reduce(ImageChops.lighter, others)


def _read_png(image_stream: bytes) -> Tuple[int, int, List[int], bytes]:
    """
    Reads the header, transparent color and image data of a grayscale or RGB PNG.

    Args:
        image_stream (bytes): The PNG, which Pillow has read.

    Returns:
        Tuple[int, int, List[int], bytes]: Its bit depth and interlace
            method (`IHDR`), the samples of its transparent color (`tRNS`),
            one for a grayscale PNG and three for an RGB one, without bits
            beyond the bit depth, and the image data of its `IDAT` chunks,
            joined.
    """
    chunks: dict = {}
    position = len(_PNG_SIGNATURE)
    while position + 8 <= len(image_stream):
        length, kind = struct.unpack_from(">I4s", image_stream, position)
        chunks.setdefault(kind, []).append(
            image_stream[position + 8 : position + 8 + length]
        )
        position += 12 + length
    _, _, depth, color_type, _, _, interlace = struct.unpack_from(
        ">IIBBBBB", chunks[b"IHDR"][0]
    )
    count = 3 if color_type == 2 else 1
    key = [
        each & ((1 << depth) - 1)
        for each in struct.unpack_from(f">{count}H", chunks[b"tRNS"][0])
    ]
    return depth, interlace, key, b"".join(chunks[b"IDAT"])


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
