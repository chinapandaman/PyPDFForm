"""
Builds the icon and the normal appearance of an image field.

An image field is a pushbutton. When an image is imported into it, Acrobat
gives it an icon (`/MK/I`), a Form XObject that paints the image, and a
normal appearance (`/AP/N`) that paints the widget's background and border
and then invokes that icon, fitted inside the widget. `build_icon` makes the
icon for an image once, and `show_icon` gives a widget an appearance that
shows it, so the widgets of a field can share one icon. Neither changes the
page's content or resources.
"""

from typing import cast

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    StreamObject,
)

from ..backends.images import get_draw_image_resolutions, get_image_dimensions
from ..backends.pypdf.adapter import (
    add_object,
    clone_drawn_xobject,
    get_dictionary,
    get_entry,
)
from ..backends.reportlab.drawing import draw_page
from ..core.pdf_names import (
    AP,
    BC,
    BG,
    BS,
    FB,
    IF,
    IX,
    KEY_I,
    MK,
    RI,
    SW,
    A,
    BBox,
    D,
    N,
    R,
    Rect,
    S,
    XObject,
)
from .widget_box import (
    build_form,
    get_border_inset,
    get_border_width,
    get_color,
    get_rotation,
    get_size,
    join,
    paint_background,
    paint_border,
)

# the name the icon gives its image, and the name an appearance gives its icon
_IMAGE_NAME = "/Im0"
_ICON_NAME = "/FRM"


def build_icon(writer: PdfWriter, image: bytes) -> IndirectObject:
    """
    Builds an icon that paints an image, owned by a writer.

    The icon is a Form XObject the size of the image in pixels, as Acrobat
    makes it, which paints the image upright. The image is encoded as when
    it is drawn on a page: a JPEG keeps its data, and the alpha channel of
    a PNG becomes a soft mask (`/SMask`), as do the transparent pixels of a
    PNG without one, and a 16-bit grayscale image is reduced to 8 bits, as
    `convert_for_drawing` describes. The icon refers only to objects of its
    own, so widgets can share it.

    Args:
        writer (PdfWriter): The writer that owns the icon.
        image (bytes): The image.

    Returns:
        IndirectObject: The writer-owned reference to the icon.

    Raises:
        OSError: If the data isn't a complete image, as
            `get_image_dimensions` describes.
    """
    width, height = get_image_dimensions(image)
    drawing = draw_page(
        (1, 1),
        [
            {
                "type": "image",
                "stream": image,
                "x": 0,
                "y": 0,
                "width": 1,
                "height": 1,
            }
        ],
        {},
    )
    icon = build_form(
        (width, height),
        [
            b"q",
            join(width, 0, 0, height, 0, 0, b"cm"),
            _invoke(_IMAGE_NAME),
            b"Q",
        ],
        _xobjects(_IMAGE_NAME, clone_drawn_xobject(writer, drawing)),
    )
    return add_object(writer, icon)


def show_icon(
    writer: PdfWriter,
    widget: DictionaryObject,
    icon: IndirectObject,
    preserve_aspect_ratio: bool,
) -> None:
    """
    Gives a widget of an image field a normal appearance that shows an icon.

    The appearance, owned by the writer, has the widget's size and rotation
    (`/MK/R`). It paints the widget's background (`/MK/BG`) and border
    (`/MK/BC` and `/BS`) and then the icon, stretched to fill the icon area
    or, with `preserve_aspect_ratio`, scaled to fit it and centered. The
    icon is clipped to the widget less its border width on each side, and
    the icon area is that box less the border width again. The border width
    is 1 when `/BS` doesn't give one, even without a border color, as in
    Acrobat's import into a widget without a border. As in Acrobat, a
    beveled or inset border counts twice, but where that leaves no icon
    area, the icon fills the box it is clipped to. When `/IF/FB` is true,
    the icon area is the whole widget, and the border is painted over the
    icon, so it stays visible.

    The widget gets the icon as `/MK/I`, a fit (`/IF`) that describes the
    scaling and centers a proportional icon, and this normal appearance,
    without a rollover or down appearance (`/AP/R` and `/AP/D`) or icon
    (`/MK/RI` and `/MK/IX`) that could show an earlier image or placeholder.
    Its other entries, such as its actions and flags, and the other entries
    of its `/AP` and `/MK`, stay, and it gets no value. The dictionaries that
    it can share with other widgets, its `/AP`, `/MK` and `/IF`, are replaced
    with copies.

    Args:
        writer (PdfWriter): The writer that owns the widget.
        widget (DictionaryObject): The widget annotation.
        icon (IndirectObject): The icon, which `build_icon` built for the
            writer.
        preserve_aspect_ratio (bool): Whether to scale the icon
            proportionally, rather than stretch it.
    """
    characteristics = DictionaryObject(get_dictionary(widget, MK) or {})
    fit = DictionaryObject(get_dictionary(characteristics, IF) or {})
    # always scale, the default
    fit.pop(SW, None)
    if preserve_aspect_ratio:
        # proportionally, the default, and centered, which is the default too,
        # but PDFium puts the icon in the lower left corner without /A when it
        # draws the widget itself, as with /NeedAppearances
        fit.pop(S, None)
        fit[NameObject(A)] = ArrayObject([FloatObject(0.5), FloatObject(0.5)])
    else:
        fit[NameObject(S)] = NameObject(A)
    for each in (RI, IX):
        characteristics.pop(each, None)
    characteristics[NameObject(IF)] = fit
    characteristics[NameObject(KEY_I)] = icon
    widget[NameObject(MK)] = characteristics

    appearances = DictionaryObject(get_dictionary(widget, AP) or {})
    for each in (R, D):
        appearances.pop(each, None)
    appearance = _build_appearance(
        widget, characteristics, _fits_bounds(fit), icon, preserve_aspect_ratio
    )
    appearances[NameObject(N)] = add_object(writer, appearance)
    widget[NameObject(AP)] = appearances


def _build_appearance(
    widget: DictionaryObject,
    characteristics: DictionaryObject,
    full_bounds: bool,
    icon: IndirectObject,
    preserve_aspect_ratio: bool,
) -> StreamObject:
    """
    Builds the normal appearance that `show_icon` gives a widget.

    Args:
        widget (DictionaryObject): The widget annotation.
        characteristics (DictionaryObject): The appearance characteristics
            (`/MK`) that `show_icon` gave the widget.
        full_bounds (bool): Whether the icon fits the full bounds of the
            widget (`/IF/FB true`).
        icon (IndirectObject): The icon, which `build_icon` built.
        preserve_aspect_ratio (bool): Whether to scale the icon
            proportionally, rather than stretch it.

    Returns:
        StreamObject: The appearance, compressed.
    """
    rotation = get_rotation(characteristics)
    width, height = get_size(widget)
    if rotation in (90, 270):
        width, height = height, width
    style = get_dictionary(widget, BS) or DictionaryObject()
    border = get_border_width(style)
    area, clip = _get_icon_area(style, border, (width, height), full_bounds)

    # build_icon gives the icon a bounding box from the origin
    icon_box = cast("ArrayObject", cast("DictionaryObject", icon.get_object())[BBox])
    _, _, icon_width, icon_height = (float(each) for each in icon_box)
    background = get_color(characteristics, BG)
    edge = paint_border(
        style, get_color(characteristics, BC), background, border, (width, height)
    )
    picture = _paint_icon((icon_width, icon_height), area, clip, preserve_aspect_ratio)
    # an icon that fits the full bounds would cover the border
    layers = picture + edge if full_bounds else edge + picture
    return build_form(
        (width, height),
        paint_background(background, width, height) + layers,
        _xobjects(_ICON_NAME, icon),
        rotation,
    )


def _get_icon_area(
    style: DictionaryObject,
    border: float,
    size: tuple[float, float],
    full_bounds: bool,
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float] | None]:
    """
    Gives the icon area of a widget and the rectangle that clips the icon.

    The clip is the widget less the border width on each side, and the icon
    area is the clip less the border width again. A beveled or inset border
    counts twice, but where that leaves no icon area, the icon area is the
    clip.

    Args:
        style (DictionaryObject): The border style (`/BS`).
        border (float): The border width.
        size (tuple[float, float]): The width and height of the appearance.
        full_bounds (bool): Whether the icon fits the full bounds of the
            widget (`/IF/FB true`), so that nothing clips it.

    Returns:
        tuple: The icon area and the clip, each as x, y, width and height,
            or None for the clip when nothing clips the icon.
    """
    width, height = size
    if full_bounds:
        return (0.0, 0.0, width, height), None
    inset = get_border_inset(style, border)
    area = (2 * inset, 2 * inset, width - 4 * inset, height - 4 * inset)
    clip = (inset, inset, width - 2 * inset, height - 2 * inset)
    # counting twice can leave no icon area where a solid border of the same
    # width leaves some; the icon then fills the clip, so it shows wherever
    # it would inside a solid border
    if inset > border and (area[2] <= 0 or area[3] <= 0):
        return clip, clip
    return area, clip


def _paint_icon(
    icon_size: tuple[float, float],
    area: tuple[float, float, float, float],
    clip: tuple[float, float, float, float] | None,
    preserve_aspect_ratio: bool,
) -> list[bytes]:
    """
    Paints the icon in its area.

    Args:
        icon_size (tuple[float, float]): The width and height of the icon's
            bounding box.
        area (tuple[float, float, float, float]): The x, y, width and height
            of the icon area.
        clip (tuple[float, float, float, float] | None): The x, y, width
            and height of the box inside the border, or None for the whole
            widget.
        preserve_aspect_ratio (bool): Whether to scale the icon
            proportionally, rather than stretch it.

    Returns:
        list[bytes]: The operations, none if the area is empty, as when the
            border leaves no room inside it.
    """
    x, y, width, height = area
    if width <= 0 or height <= 0:
        return []
    if preserve_aspect_ratio:
        x, y, width, height = get_draw_image_resolutions(
            {Rect: (x, y, x + width, y + height)}, True, *icon_size
        )
    icon_width, icon_height = icon_size
    operations = [b"q"]
    if clip is not None:
        operations.append(join(*clip, b"re W n"))
    operations += [
        join(*area, b"re W n"),
        join(width / icon_width, 0, 0, height / icon_height, x, y, b"cm"),
        _invoke(_ICON_NAME),
        b"Q",
    ]
    return operations


def _fits_bounds(fit: DictionaryObject) -> bool:
    """Whether an icon fits the full bounds of its widget (`/IF/FB true`)."""
    value = get_entry(fit, FB)
    return isinstance(value, BooleanObject) and bool(value.value)


def _invoke(name: str) -> bytes:
    """An operation that paints the XObject with this name in the resources."""
    return name.encode("ascii") + b" Do"


def _xobjects(name: str, xobject: IndirectObject) -> DictionaryObject:
    """The resources of a Form XObject that paints one XObject by this name."""
    return DictionaryObject(
        {NameObject(XObject): DictionaryObject({NameObject(name): xobject})}
    )
