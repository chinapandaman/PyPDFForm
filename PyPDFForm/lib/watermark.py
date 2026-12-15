# -*- coding: utf-8 -*-
"""
Module related to adding watermarks to a PDF.

This module provides functionalities to add watermarks to existing PDF documents.
It supports drawing text, lines, and images as watermarks.
The module also includes functions to merge these watermarks with the original PDF content
and to copy specific widgets from the watermarks to the original PDF.
"""

from collections import defaultdict
from collections.abc import Callable
from io import BytesIO
from typing import Dict, List, Optional

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, StreamObject
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from .cache import cached
from .clone import ClonePlan, SourceCopies
from .constants import Font, FontDescriptor, Resources
from .patterns import get_widget_key
from .utils import append_annotations, get_dictionary, map_page_references


@cached
def _get_image_reader(image_stream: bytes) -> ImageReader:
    """
    Creates a cached ReportLab image reader for an image byte stream.

    Args:
        image_stream (bytes): The image data as a byte stream.

    Returns:
        ImageReader: The cached ReportLab image reader.
    """
    reader = ImageReader(BytesIO(image_stream))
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
    Draws a line on the given canvas with the specified source and destination coordinates, and color.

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

    canvas.drawImage(
        _get_image_reader(image_stream),
        coordinate_x,
        coordinate_y,
        width=width,
        height=height,
        mask="auto",
    )


def create_watermarks_and_draw(
    pdf: bytes, to_draw: List[dict], font_mapping: Optional[Dict[str, str]] = None
) -> List[bytes]:
    """
    Creates a watermark PDF for each page of the input PDF based on the drawing instructions.

    This function reads the input PDF to determine page sizes, then uses ReportLab
    to create a separate, single-page PDF (a watermark) for each page that has
    drawing instructions. The returned list is aligned to the input PDF page
    count; pages without drawing instructions contain ``b""``.

    Args:
        pdf (bytes): The original PDF file as a byte stream.
        to_draw (List[dict]): A list of drawing instructions, where each dictionary
            must contain a "page_number" key (1-based) and a "type" key
            ("image", "text", "line", "rect", "circle", or "ellipse") along
            with type-specific parameters.
        font_mapping (Optional[Dict[str, str]]): A dictionary mapping original font names
            to temporary unique font names used by ReportLab.

    Returns:
        List[bytes]: A list of watermark PDF byte streams. An empty byte string (b"")
            is used for pages without any drawing instructions.
    """
    type_to_func = {
        "image": draw_image,
        "text": draw_text,
        "line": draw_line,
        "rect": draw_rect,
        "circle": draw_circle,
        "ellipse": draw_ellipse,
    }

    page_to_to_draw = defaultdict(list)
    for each in to_draw:
        page_to_to_draw[each["page_number"]].append(each)

    pdf_file = PdfReader(BytesIO(pdf))
    page_count = len(pdf_file.pages)
    result = [b""] * page_count
    font_mapping = font_mapping or {}

    for page_num in range(1, page_count + 1):
        elements = page_to_to_draw.get(page_num, [])
        if not elements:
            continue

        page = pdf_file.pages[page_num - 1]
        buff = BytesIO()

        canvas = Canvas(
            buff,
            pagesize=(
                float(page.mediabox[2]),
                float(page.mediabox[3]),
            ),
        )

        for element in elements:
            type_to_func[element["type"]](canvas, **element, font_mapping=font_mapping)

        canvas.save()
        buff.seek(0)
        result[page_num - 1] = buff.read()

    return result


def _same_font_data(existing, generated) -> bool:
    """Compare a page resource against the finite tree of a ReportLab font.

    Object numbers belong to separate PDFs. Compare the full dictionaries,
    including widths, mappings and encoded stream bytes. A subset name alone
    can refer to different glyphs on each draw.
    """
    if type(existing) is not type(generated):
        return False
    if isinstance(generated, StreamObject):
        # Stream dictionary equality ignores the payload. Avoid decoding input PDFs.
        return existing == generated and existing._data == generated._data  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001 # pylint: disable=W0212
    if isinstance(generated, DictionaryObject):
        return existing.keys() == generated.keys() and all(
            _same_font_data(existing[key], generated[key]) for key in generated
        )
    if isinstance(generated, ArrayObject):
        return len(existing) == len(generated) and all(
            _same_font_data(left, right)
            for left, right in zip(existing, generated, strict=True)
        )
    return existing == generated


def _reuse_page_fonts(page: DictionaryObject, watermark: DictionaryObject) -> None:
    """Give pypdf the destination reference when merging an identical font.

    merge_page tries the original name, then its numbered alternatives until
    the first free name. A matching reference makes it reuse that name and
    rewrite the incoming content without cloning the font again.
    """
    resources = get_dictionary(page, Resources)
    fonts = get_dictionary(resources, Font) if resources is not None else None
    if not fonts:
        return
    incoming = watermark[Resources].get(Font, DictionaryObject()).get_object()
    # Leave standard-font-only drawings and coordinate grids unchanged.
    if not any(FontDescriptor in incoming[name] for name in incoming):
        return
    for name in incoming:
        candidate = name
        suffix = 0
        while candidate in fonts:
            ref = fonts.raw_get(candidate)
            if isinstance(ref, IndirectObject) and _same_font_data(
                ref.get_object(), incoming[name]
            ):
                incoming[name] = ref
                break
            candidate = f"{name}-{suffix}"
            suffix += 1


def merge_watermarks_with_pdf(
    pdf: bytes,
    watermarks: List[bytes],
) -> bytes:
    """
    Merges the generated watermarks with the original PDF content.

    This function takes a PDF file and a list of page-aligned watermarks as
    input. Each non-empty watermark stream is read as a single-page PDF and
    merged into the corresponding output page.

    Args:
        pdf (bytes): The PDF file as a byte stream.
        watermarks (List[bytes]): A list of byte streams, where each element represents the watermark for a specific page.

    Returns:
        bytes: A byte stream representing the merged PDF with watermarks applied.
    """
    result = BytesIO()
    output = PdfWriter(BytesIO(pdf))

    for i, page in enumerate(output.pages):
        if watermarks[i]:
            watermark = PdfReader(BytesIO(watermarks[i]))
            if watermark.pages:
                overlay = watermark.pages[0]
                _reuse_page_fonts(page, overlay)
                page.merge_page(overlay)

    output.write(result)
    result.seek(0)
    return result.read()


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
    watermarks: List[bytes],
    keys: List[str],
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
        watermarks (List[bytes]): A list of PDF byte streams, one per page.
        keys (List[str]): A list of widget keys to copy.

    Returns:
        bytes: The modified PDF byte stream with copied widgets.

    Raises:
        ValueError: If a copied widget refers to content of a watermark page
            that has no output page.
    """
    pdf_writer = PdfWriter(BytesIO(pdf))

    select = _select_widgets(set(keys))
    for index, stream in enumerate(watermarks):
        if not stream:
            continue
        reader = PdfReader(BytesIO(stream))
        targets = list(pdf_writer.pages[index : index + 1]) * len(reader.pages)
        plan = ClonePlan(
            SourceCopies(reader),
            pdf_writer,
            map_page_references(reader.pages, targets),
            select,
        )
        append_annotations(plan, targets)

    with BytesIO() as f:
        pdf_writer.write(f)
        f.seek(0)
        return f.read()
