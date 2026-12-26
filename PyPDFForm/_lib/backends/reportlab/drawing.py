"""Render a single page of drawing instructions or fields with ReportLab."""

from collections.abc import Iterable
from functools import lru_cache
from inspect import signature
from io import BytesIO

from reportlab.lib.colors import Color
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfdoc import PDFDocument, PDFImageXObject
from reportlab.pdfgen.canvas import Canvas

from ...core.cache import cached
from ..images import convert_for_drawing

# reportlab acroform func
_FIELD_FLAGS = "fieldFlags"
_REQUIRED_FLAG_NAME = "required"


def draw_page(
    size: tuple[float, float], elements: list[dict], font_mapping: dict[str, str]
) -> bytes:
    """Render in order while the caller owns the temporary font names."""
    type_to_func = {
        "image": draw_image,
        "text": draw_text,
        "line": draw_line,
        "rect": draw_rect,
        "circle": draw_circle,
        "ellipse": draw_ellipse,
    }

    with BytesIO() as buffer:
        canvas = Canvas(buffer, pagesize=size)
        for element in elements:
            type_to_func[element["type"]](canvas, **element, font_mapping=font_mapping)
        canvas.save()
        return buffer.getvalue()


def field_color(value: tuple) -> Color:
    """Convert an RGB or RGBA field parameter."""
    return Color(value[0], value[1], value[2], value[3] if len(value) == 4 else 1)


@lru_cache(maxsize=8)
def _get_default_field_flags(acro_form_class: type, acro_form_func: str) -> tuple:
    """
    Retrieves the default field flags for a ReportLab AcroForm method.

    Args:
        acro_form_class (type): The ReportLab AcroForm class.
        acro_form_func (str): The AcroForm method name.

    Returns:
        tuple: The default field flags split into individual flag names.
    """
    default_flags = signature(getattr(acro_form_class, acro_form_func)).parameters.get(
        _FIELD_FLAGS
    )
    return (
        tuple(default_flags.default.split(" "))
        if default_flags and default_flags.default
        else ()
    )


def field_page(
    size: tuple[float, float], fields: Iterable[tuple[str, dict]] = ()
) -> bytes:
    """Always emit one page, including for blank pages and signature overlays."""
    with BytesIO() as buffer:
        canvas = Canvas(buffer, pagesize=size)
        for method, parameters in fields:
            options = parameters.copy()
            flags = set(_get_default_field_flags(type(canvas.acroForm), method))
            if options.pop(_REQUIRED_FLAG_NAME, False):
                flags.add(_REQUIRED_FLAG_NAME)
            else:
                flags.discard(_REQUIRED_FLAG_NAME)
            options[_FIELD_FLAGS] = " ".join(flags)
            getattr(canvas.acroForm, method)(**options)
        canvas.showPage()
        canvas.save()
        return buffer.getvalue()


@cached
def _get_image_reader(image_stream: bytes) -> ImageReader:
    """
    Creates a cached ReportLab image reader for an image byte stream.

    An image that ReportLab would draw wrong, such as a 16-bit grayscale
    image or a grayscale or RGB PNG with a transparent color, is converted
    first, as `convert_for_drawing` describes, so it keeps its shades and
    its transparency. The converted image is checked against the size limit
    that `ImageReader.set_max_image_size` sets, as ReportLab checks each
    image that it opens itself.

    Args:
        image_stream (bytes): The image data as a byte stream.

    Returns:
        ImageReader: The cached ReportLab image reader.
    """
    converted = convert_for_drawing(image_stream)
    if converted is None:
        reader = ImageReader(BytesIO(image_stream))
    else:
        # ReportLab doesn't check the size of an image that it is given
        ImageReader.check_pil_image_size(converted)
        reader = ImageReader(converted)
    # ReportLab would otherwise materialize these bytes after insertion.
    reader.getRGBData()
    # drawImage with mask="auto" also decodes the alpha channel.
    alpha = getattr(reader, "_dataA", None)
    if alpha is not None:
        alpha.getRGBData()
    return reader


def draw_text(canvas: Canvas, **kwargs) -> None:
    """
    Draws a text string on the given canvas using the specified font, size, and color.
    Supports multiline text by splitting the input string by newline characters.
    The optional `font_mapping` keyword maps PyPDFForm font names to temporary
    ReportLab font names registered for the current drawing operation.

    Args:
        canvas (Canvas): The ReportLab Canvas object to draw on.
        **kwargs: Keyword arguments containing the text's properties and coordinates.
            - widget: The widget object containing font, font_size, font_color, and value.
            - x (float): The x-coordinate of the text's starting point.
            - y (float): The y-coordinate of the text's starting point.

    Returns:
        None
    """
    widget = kwargs["widget"]
    coordinate_x = kwargs["x"]
    coordinate_y = kwargs["y"]
    font_mapping = kwargs.get("font_mapping", {})

    text_to_draw = widget.value
    canvas.setFont(font_mapping.get(widget.font, widget.font), widget.font_size)
    canvas.setFillColorRGB(
        widget.font_color[0], widget.font_color[1], widget.font_color[2]
    )
    text_obj = canvas.beginText(coordinate_x, coordinate_y)
    for line in text_to_draw.split("\n"):
        text_obj.textLine(line)
    canvas.drawText(text_obj)


def draw_line(canvas: Canvas, **kwargs) -> None:
    """
    Draws a line between the given coordinates in the specified color.

    Args:
        canvas (Canvas): The ReportLab Canvas object to draw on.
        **kwargs: Keyword arguments containing the line's properties and coordinates.
            - src_x (float): The x-coordinate of the line's starting point.
            - src_y (float): The y-coordinate of the line's starting point.
            - dest_x (float): The x-coordinate of the line's ending point.
            - dest_y (float): The y-coordinate of the line's ending point.
            - color (tuple): A tuple representing the RGB color of the line.

    Returns:
        None
    """
    src_x = kwargs["src_x"]
    src_y = kwargs["src_y"]
    dest_x = kwargs["dest_x"]
    dest_y = kwargs["dest_y"]
    color = kwargs["color"]

    canvas.setStrokeColorRGB(*(color))
    canvas.line(src_x, src_y, dest_x, dest_y)


def draw_rect(canvas: Canvas, **kwargs) -> None:
    """
    Draws a rectangle on the given canvas with the specified coordinates, dimensions, and color.
    The rectangle is filled only when `fill_color` is truthy; otherwise only the
    outline is drawn.

    Args:
        canvas (Canvas): The ReportLab Canvas object to draw on.
        **kwargs: Keyword arguments containing the rectangle's properties and coordinates.
            - x (float): The x-coordinate of the rectangle's bottom-left corner.
            - y (float): The y-coordinate of the rectangle's bottom-left corner.
            - width (float): The width of the rectangle.
            - height (float): The height of the rectangle.
            - color (tuple): A tuple representing the RGB color of the rectangle's outline.
            - fill_color (tuple): A tuple representing the RGB color of the rectangle's fill.

    Returns:
        None
    """
    x = kwargs["x"]
    y = kwargs["y"]
    width = kwargs["width"]
    height = kwargs["height"]
    color = kwargs["color"]
    fill_color = kwargs["fill_color"]

    canvas.setStrokeColorRGB(*(color))

    fill = 0
    canvas.saveState()
    if fill_color:
        canvas.setFillColorRGB(*(fill_color))
        fill = 1

    canvas.rect(x, y, width, height, fill=fill)
    canvas.restoreState()


def draw_circle(canvas: Canvas, **kwargs) -> None:
    """
    Draws a circle on the given canvas with the specified center coordinates, radius, and color.
    The circle is filled only when `fill_color` is truthy; otherwise only the
    outline is drawn.

    Args:
        canvas (Canvas): The ReportLab Canvas object to draw on.
        **kwargs: Keyword arguments containing the circle's properties and coordinates.
            - center_x (float): The x-coordinate of the circle's center.
            - center_y (float): The y-coordinate of the circle's center.
            - radius (float): The radius of the circle.
            - color (tuple): A tuple representing the RGB color of the circle's outline.
            - fill_color (tuple): A tuple representing the RGB color of the circle's fill.

    Returns:
        None
    """
    center_x = kwargs["center_x"]
    center_y = kwargs["center_y"]
    radius = kwargs["radius"]
    color = kwargs["color"]
    fill_color = kwargs["fill_color"]

    canvas.setStrokeColorRGB(*(color))

    fill = 0
    canvas.saveState()
    if fill_color:
        canvas.setFillColorRGB(*(fill_color))
        fill = 1

    canvas.circle(center_x, center_y, radius, fill=fill)
    canvas.restoreState()


def draw_ellipse(canvas: Canvas, **kwargs) -> None:
    """
    Draws an ellipse on the given canvas defined by its bounding box coordinates and color.
    The ellipse is filled only when `fill_color` is truthy; otherwise only the
    outline is drawn.

    Args:
        canvas (Canvas): The ReportLab Canvas object to draw on.
        **kwargs: Keyword arguments containing the ellipse's properties and coordinates.
            - x1 (float): The x-coordinate of the first corner of the bounding box.
            - y1 (float): The y-coordinate of the first corner of the bounding box.
            - x2 (float): The x-coordinate of the second corner of the bounding box.
            - y2 (float): The y-coordinate of the second corner of the bounding box.
            - color (tuple): A tuple representing the RGB color of the ellipse's outline.
            - fill_color (tuple): A tuple representing the RGB color of the ellipse's fill.

    Returns:
        None
    """
    x1 = kwargs["x1"]
    y1 = kwargs["y1"]
    x2 = kwargs["x2"]
    y2 = kwargs["y2"]
    color = kwargs["color"]
    fill_color = kwargs["fill_color"]

    canvas.setStrokeColorRGB(*(color))

    fill = 0
    canvas.saveState()
    if fill_color:
        canvas.setFillColorRGB(*(fill_color))
        fill = 1

    canvas.ellipse(x1, y1, x2, y2, fill=fill)
    canvas.restoreState()


def draw_image(canvas: Canvas, **kwargs) -> None:
    """
    Draws an image on the given canvas, scaling it to fit within the specified width and height.

    The image's alpha channel becomes a soft mask, as do the transparent
    pixels of an image without one, as `_get_image_reader` describes. The
    canvas paints this image, with a mask of its size, as `_keep_image`
    describes.

    Args:
        canvas (Canvas): The ReportLab Canvas object to draw on.
        **kwargs: Keyword arguments containing the image's properties and coordinates.
            - stream (bytes): The image data as a byte stream.
            - x (float): The x-coordinate of the image's bottom-left corner.
            - y (float): The y-coordinate of the image's bottom-left corner.
            - width (float): The desired width of the image.
            - height (float): The desired height of the image.

    Returns:
        None
    """
    image_stream = kwargs["stream"]
    coordinate_x = kwargs["x"]
    coordinate_y = kwargs["y"]
    width = kwargs["width"]
    height = kwargs["height"]

    reader = _get_image_reader(image_stream)
    canvas.drawImage(
        reader,
        coordinate_x,
        coordinate_y,
        width=width,
        height=height,
        mask="auto",
    )
    _keep_image(canvas, reader)


def _keep_image(canvas: Canvas, reader: ImageReader) -> None:
    """
    Makes a canvas paint the image it drew last, with a soft mask of its size.

    ReportLab names an image after its color and alpha samples, and a soft
    mask after its alpha samples, without their sizes, and looks up both by
    the same names. So it can paint an earlier image of another size with
    the same samples in place of the image, or the soft mask of an earlier
    image whose alpha samples are the image's color and alpha samples, and
    it can give the image the soft mask of an earlier image of another size.
    Unless the object painted has the reader's size and has a soft mask
    exactly when the reader has an alpha channel, the image is registered
    under a name of its own, as `_register_image` describes, and painted
    instead. A soft mask of another size is replaced with one of the image's
    size. Later images and masks of the same samples and size share these,
    and the others keep the names that ReportLab gave them.

    Args:
        canvas (Canvas): The canvas that drew the image.
        reader (ImageReader): The image's reader.
    """
    document = canvas._doc  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]  # noqa: SLF001 # pylint: disable=W0212
    objects = document.idToObject
    alpha = getattr(reader, "_dataA", None)
    width, height = reader.getSize()
    # drawImage records the name of each image it draws, the last one last
    drawn = canvas._formsinuse[-1]  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]  # noqa: SLF001 # pylint: disable=W0212
    painted = document.getXObjectName(drawn)
    image = objects[painted]
    if (image.width, image.height, hasattr(image, "smask")) != (
        width,
        height,
        alpha is not None,
    ):
        # ReportLab's names end with the digest, so it gives no name like these
        kind = "opaque" if alpha is None else "alpha"
        own = f"{drawn}.image.{width}x{height}.{kind}"
        registered = document.getXObjectName(own)
        if registered not in objects:
            _register_image(document, own, reader)
        image = objects[registered]
        code = canvas._code  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]  # noqa: SLF001 # pylint: disable=W0212
        # the operator that drawImage just wrote is the last to paint the object
        index = len(code) - 1 - code[::-1].index(f"/{painted} Do")
        code[index] = f"/{registered} Do"
        canvas._formsinuse[-1] = own  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]  # noqa: SLF001 # pylint: disable=W0212
    if alpha is None:
        return
    shared = image.smask.name
    if (objects[shared].width, objects[shared].height) == (width, height):
        return
    # only a name for ReportLab: a mask isn't a resource of the page
    name = f"{shared}.{width}x{height}"
    mask = objects.get(name)
    if mask is None:
        mask = PDFImageXObject(name, alpha)
    image.smask = document.Reference(mask, name)


def _register_image(document: PDFDocument, name: str, reader: ImageReader) -> None:
    """
    Registers an image under a name, as drawImage registers an image.

    Its soft mask, if it has one, is registered under ReportLab's name for
    the mask's samples, unless an object has that name already, which the
    image refers to instead.

    Args:
        document (PDFDocument): The canvas's document.
        name (str): The image's name, which `getXObjectName` turns into the
            name it is registered under.
        reader (ImageReader): The image's reader.
    """
    image = PDFImageXObject(name, reader, mask="auto")
    mask = getattr(image, "_smask", None)
    if mask is not None:
        registered = document.getXObjectName(mask.name)
        known = document.idToObject.get(registered, mask)
        # the stubs omit the entry
        image.smask = document.Reference(known, registered)  # pyright: ignore[reportAttributeAccessIssue]
    document.Reference(image, document.getXObjectName(name))
