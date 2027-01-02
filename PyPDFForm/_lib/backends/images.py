"""
This module provides functionalities for handling images within PyPDFForm.

It includes functions for rotating images, retrieving image dimensions, and
calculating the resolutions for drawing an image on a PDF page, taking into
account whether to preserve the aspect ratio.
"""

import struct
import sys
from functools import reduce
from io import BytesIO

from PIL import Image, ImageChops
from PIL.TiffImagePlugin import (
    BITSPERSAMPLE,
    PHOTOMETRIC_INTERPRETATION,
    TiffImageFile,
)

from ..core.cache import cached
from ..core.pdf_names import Rect

# the signature that starts a PNG, before its chunks
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# the raw modes that decode the high byte of each sample of a 16-bit
# grayscale image, by its Pillow mode, whose byte order they follow
_HIGH_BYTES = {
    "I;16": "L;16",
    "I;16L": "L;16",
    "I;16B": "L;16B",
    "I;16N": "L;16" if sys.byteorder == "little" else "L;16B",
}


@cached
def rotate_image(image_stream: bytes, rotation: float | int) -> bytes:
    """
    Rotates an image by a specified angle in degrees.

    This function takes an image stream as bytes and rotates it using the PIL library.
    The rotation is performed around the center of the image, and the expand=True
    parameter ensures that the entire rotated image is visible, even if it extends
    beyond the original image boundaries.

    An image that ReportLab would draw wrong is converted first, as
    `convert_for_drawing` describes, and saved as a PNG. Pillow reduces a
    PNG's samples to 8 bits when it reads them but keeps its transparent
    color, so the rotated PNG it saves would otherwise mark other pixels
    transparent, and it saves a 12-bit TIFF as a 16-bit one, whose samples
    would then be reduced as 16-bit samples.

    Args:
        image_stream (bytes): The image data as bytes.
        rotation (float | int): The rotation angle in degrees. Positive values
            rotate the image counterclockwise, while negative values rotate it clockwise.

    Returns:
        bytes: The rotated image data as bytes.
    """
    converted = convert_for_drawing(image_stream)
    buff = BytesIO(image_stream)
    image = Image.open(buff)

    rotated_buff = BytesIO()
    if converted is None:
        image.rotate(rotation, expand=True).save(rotated_buff, format=image.format)
    else:
        converted.rotate(rotation, expand=True).save(rotated_buff, format="PNG")
    rotated_buff.seek(0)

    result = rotated_buff.read()

    buff.close()
    rotated_buff.close()

    return result


def get_image_dimensions(image_stream: bytes) -> tuple[float, float]:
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
        tuple[float, float]: The width and height of the image in pixels.

    Raises:
        OSError: If the data isn't a complete image, such as PIL's
            `UnidentifiedImageError`, or `OSError` for a truncated image.
    """
    with Image.open(BytesIO(image_stream)) as image:
        image.load()
        return image.size


def convert_for_drawing(image_stream: bytes) -> Image.Image | None:
    """
    Converts an image that ReportLab would draw wrong into one it draws right.

    ReportLab, like Pillow's conversions to other modes, clips each sample of
    a 16-bit grayscale image to 8 bits, which paints all but the darkest
    shades white. Such an image is reduced to 8-bit grayscale, as
    `_reduce_gray_samples` describes, so each shade keeps its own gray.

    A grayscale or RGB PNG can mark a color as transparent (`tRNS`) without
    an alpha channel. ReportLab's automatic masking ignores a transparent
    color, so such an image is converted to RGBA, which ReportLab draws with
    a soft mask. The color is matched at the PNG's own bit depth, as
    `_get_color_key_alpha` describes, and a 16-bit grayscale PNG is reduced
    first. ReportLab masks a palette PNG when Pillow puts its transparency
    in the image's info dictionary. Pillow can also store alpha values in
    the palette itself. In that case, conversion to RGBA makes the alpha
    channel visible to ReportLab. Other images with transparent pixels
    but no alpha channel, such as GIFs, are converted as Pillow reads them.

    Args:
        image_stream (bytes): The image data as bytes.

    Returns:
        Image.Image | None: The converted image, an 8-bit grayscale or an
            RGBA one, or None for an image that needs no conversion.
    """
    with Image.open(BytesIO(image_stream)) as image:
        reduced = _reduce_gray_samples(image)
        is_png = image.format == "PNG"
        if is_png and image.mode == "P":
            needs_alpha = (
                image.has_transparency_data and "transparency" not in image.info
            )
            return image.convert("RGBA") if needs_alpha else None
        if "transparency" not in image.info or "A" in image.getbands():
            return reduced
        rgba = (image if reduced is None else reduced).convert("RGBA")
        if is_png:
            rgba.putalpha(_get_color_key_alpha(image_stream, image))
        return rgba


def _reduce_gray_samples(image: Image.Image) -> Image.Image | None:
    """
    Reduces a 16-bit grayscale image to 8 bits.

    Each sample keeps its top 8 bits, as Pillow keeps the high byte of each
    sample of the other 16-bit PNGs, so 49152 out of 65535 becomes 192 out
    of 255. Pillow reads a 12-bit grayscale TIFF as a 16-bit image without
    scaling its samples, so each of them keeps the top 8 of its 12 bits.
    Pillow inverts the samples of an 8-bit grayscale TIFF whose 0 is white
    (`PhotometricInterpretation` 0, which Pillow also assumes without the
    tag), but not those of a 16-bit one, so the 8-bit samples are inverted,
    and 0 out of 65535 becomes 255.

    Args:
        image (Image.Image): The image, as Pillow opened it.

    Returns:
        Image.Image | None: The 8-bit grayscale image, or None for an image
            that isn't 16-bit grayscale.
    """
    raw = _HIGH_BYTES.get(image.mode)
    if raw is None:
        return None
    depth, white_is_zero = 16, False
    if isinstance(image, TiffImageFile):
        depth = image.tag_v2.get(BITSPERSAMPLE, (depth,))[0]
        white_is_zero = image.tag_v2.get(PHOTOMETRIC_INTERPRETATION, 0) == 0
    if depth < 16:
        # Pillow reads a TIFF of fewer bits only as I;16, which this scales
        # to 16 bits exactly
        image = image.point(lambda each: each * (1 << (16 - depth)))
    reduced = Image.frombytes("L", image.size, image.tobytes(), "raw", raw)
    # the top 8 bits of an inverted sample are its top 8 bits inverted
    return ImageChops.invert(reduced) if white_is_zero else reduced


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


def _read_png(image_stream: bytes) -> tuple[int, int, list[int], bytes]:
    """
    Reads the header, transparent color and image data of a grayscale or RGB PNG.

    Args:
        image_stream (bytes): The PNG, which Pillow has read.

    Returns:
        tuple[int, int, list[int], bytes]: Its bit depth and interlace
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
) -> tuple[float, float, float, float]:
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
        tuple[float, float, float, float]: A tuple containing the x, y coordinates,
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
