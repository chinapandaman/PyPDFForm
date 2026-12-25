# -*- coding: utf-8 -*-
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

from typing import Optional, cast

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

from .constants import (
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
    B,
    BBox,
    D,
    Form,
    Matrix,
    N,
    R,
    Rect,
    Resources,
    S,
    Subtype,
    U,
    W,
    XObject,
)
from .constants import Type as PdfType
from .errors import UnsupportedFeatureValueError
from .image import get_draw_image_resolutions, get_image_dimensions
from .pypdf_adapter import (
    add_object,
    clone_drawn_xobject,
    get_array,
    get_dictionary,
    get_entry,
    get_name,
)
from .patterns import get_field_rect
from .reportlab_drawing import draw_page

# the name the icon gives its image, and the name an appearance gives its icon
_IMAGE_NAME = "/Im0"
_ICON_NAME = "/FRM"
# the format of the numbers an icon or appearance writes: six decimal places,
# enough to scale an icon thousands of pixels wide to a fraction of a point
_NUMBER_FORMAT = ".6f"
# the matrix of an appearance for each rotation of its widget (/MK/R), which
# turns it counterclockwise on the page
_ROTATIONS = {
    0: (1, 0, 0, 1, 0, 0),
    90: (0, 1, -1, 0, 0, 0),
    180: (-1, 0, 0, -1, 0, 0),
    270: (0, -1, 1, 0, 0, 0),
}
# the operators that set the fill and the stroke color, by number of components
_FILL_COLOR = {1: b"g", 3: b"rg", 4: b"k"}
_STROKE_COLOR = {1: b"G", 3: b"RG", 4: b"K"}
# the dash pattern of a dashed border (/BS/S /D) without one (/BS/D)
_DASH = (3.0,)
# the gray levels of the upper left and lower right edges inside a beveled
# (/B) and an inset (/I) border; over a gray or RGB background, Acrobat
# paints the lower right edge of a beveled border in the background
# darkened by _DARKER instead
_BEVELS = {B: (1.0, 0.5), KEY_I: (0.5, 0.75)}
_DARKER = 0.25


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
    icon = _form(
        (width, height),
        [
            b"q",
            _join(width, 0, 0, height, 0, 0, b"cm"),
            _invoke(_IMAGE_NAME),
            b"Q",
        ],
        (_IMAGE_NAME, clone_drawn_xobject(writer, drawing)),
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
    rotation = _get_rotation(characteristics)
    width, height = _get_size(widget)
    if rotation in (90, 270):
        width, height = height, width
    style = get_dictionary(widget, BS) or DictionaryObject()
    border = _get_border_width(style)
    area, clip = _get_icon_area(style, border, (width, height), full_bounds)

    # build_icon gives the icon a bounding box from the origin
    icon_box = cast("ArrayObject", cast("DictionaryObject", icon.get_object())[BBox])
    _, _, icon_width, icon_height = (float(each) for each in icon_box)
    background = _get_color(characteristics, BG)
    edge = _paint_border(
        style, _get_color(characteristics, BC), background, border, (width, height)
    )
    picture = _paint_icon((icon_width, icon_height), area, clip, preserve_aspect_ratio)
    # an icon that fits the full bounds would cover the border
    layers = picture + edge if full_bounds else edge + picture
    return _form(
        (width, height),
        _paint_background(background, width, height) + layers,
        (_ICON_NAME, icon),
        _ROTATIONS[rotation],
    )


def _get_icon_area(
    style: DictionaryObject,
    border: float,
    size: tuple[float, float],
    full_bounds: bool,
) -> tuple[
    tuple[float, float, float, float], Optional[tuple[float, float, float, float]]
]:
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
    # a beveled or inset border counts twice, for its edges inside it
    inset = 2 * border if _get_border_style(style) in _BEVELS else border
    area = (2 * inset, 2 * inset, width - 4 * inset, height - 4 * inset)
    clip = (inset, inset, width - 2 * inset, height - 2 * inset)
    # counting twice can leave no icon area where a solid border of the same
    # width leaves some; the icon then fills the clip, so it shows wherever
    # it would inside a solid border
    if inset > border and (area[2] <= 0 or area[3] <= 0):
        return clip, clip
    return area, clip


def _paint_background(
    color: Optional[tuple[float, ...]], width: float, height: float
) -> list[bytes]:
    """Fill the widget with its background color, if it has one."""
    if color is None:
        return []
    return [
        b"q",
        _join(*color, _FILL_COLOR[len(color)]),
        _join(0, 0, width, height, b"re f"),
        b"Q",
    ]


def _paint_border(
    style: DictionaryObject,
    color: Optional[tuple[float, ...]],
    background: Optional[tuple[float, ...]],
    border: float,
    size: tuple[float, float],
) -> list[bytes]:
    """
    Strokes the widget's border inside its edges, as its style (`/BS/S`) says.

    A beveled or inset border also has an upper left and a lower right edge,
    as wide as the border, inside it. They are gray, except that the lower
    right edge of a beveled border darkens a gray or RGB background, as in
    Acrobat.

    Args:
        style (DictionaryObject): The border style (`/BS`), empty for a
            solid border.
        color (Optional[tuple[float, ...]]): The border color, or None for no
            border.
        background (Optional[tuple[float, ...]]): The background color, or
            None for no background.
        border (float): The border width.
        size (tuple[float, float]): The width and height of the appearance.

    Returns:
        list[bytes]: The operations.
    """
    if color is None or border <= 0:
        return []
    width, height = size
    kind = _get_border_style(style)
    half = border / 2
    operations = []
    # the edges come first, as in Acrobat, so that the border stays sharp
    # where they meet
    if kind in _BEVELS:
        light, dark = _get_edge_colors(kind, background)
        outer, inner = border, 2 * border
        right, top = width - outer, height - outer
        inner_right, inner_top = width - inner, height - inner
        operations += [
            b"q",
            _join(*light, _FILL_COLOR[len(light)]),
            _join(outer, outer, b"m", outer, top, b"l", right, top, b"l"),
            _join(inner_right, inner_top, b"l", inner, inner_top, b"l"),
            _join(inner, inner, b"l f"),
            _join(*dark, _FILL_COLOR[len(dark)]),
            _join(right, top, b"m", right, outer, b"l", outer, outer, b"l"),
            _join(inner, inner, b"l", inner_right, inner, b"l"),
            _join(inner_right, inner_top, b"l f"),
            b"Q",
        ]
    operations += [b"q", _join(*color, _STROKE_COLOR[len(color)]), _join(border, b"w")]
    if kind == D:
        dash = _get_dash(style)
        operations.append(b"[" + _join(*dash) + b"] 0 d")
    if kind == U:
        operations.append(_join(0, half, b"m", width, half, b"l S"))
    else:
        operations.append(_join(half, half, width - border, height - border, b"re S"))
    operations.append(b"Q")
    return operations


def _paint_icon(
    icon_size: tuple[float, float],
    area: tuple[float, float, float, float],
    clip: Optional[tuple[float, float, float, float]],
    preserve_aspect_ratio: bool,
) -> list[bytes]:
    """
    Paints the icon in its area.

    Args:
        icon_size (tuple[float, float]): The width and height of the icon's
            bounding box.
        area (tuple[float, float, float, float]): The x, y, width and height
            of the icon area.
        clip (Optional[tuple[float, float, float, float]]): The x, y, width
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
        operations.append(_join(*clip, b"re W n"))
    operations += [
        _join(*area, b"re W n"),
        _join(width / icon_width, 0, 0, height / icon_height, x, y, b"cm"),
        _invoke(_ICON_NAME),
        b"Q",
    ]
    return operations


def _get_size(widget: DictionaryObject) -> tuple[float, float]:
    """The width and height of a widget's rectangle, or 0 without a valid one."""
    try:
        _, _, width, height = get_field_rect(widget)
    except UnsupportedFeatureValueError:
        return 0.0, 0.0
    return width, height


def _get_rotation(characteristics: DictionaryObject) -> int:
    """A widget's rotation (`/MK/R`), or 0 when it isn't a multiple of 90."""
    value = _get_number(get_entry(characteristics, R))
    rotation = 0.0 if value is None else value % 360
    return int(rotation) if rotation in _ROTATIONS else 0


def _get_border_width(style: DictionaryObject) -> float:
    """A widget's border width (`/BS/W`), 1 by default, or 0 if negative."""
    value = _get_number(get_entry(style, W))
    return 1.0 if value is None else max(value, 0.0)


def _get_border_style(style: DictionaryObject) -> str:
    """A widget's border style (`/BS/S`), solid by default."""
    return get_name(style, S) or S


def _get_edge_colors(
    kind: str, background: Optional[tuple[float, ...]]
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """The colors of the upper left and lower right edges of a border style."""
    light, dark = _BEVELS[kind]
    if kind == B and background is not None and len(background) in (1, 3):
        return (light,), tuple(max(each - _DARKER, 0.0) for each in background)
    return (light,), (dark,)


def _get_dash(style: DictionaryObject) -> tuple[float, ...]:
    """The dash pattern of a dashed border, or the default for an invalid one."""
    value = get_entry(style, D)
    numbers = _get_numbers(value) if isinstance(value, ArrayObject) else None
    if numbers is None or any(each < 0 for each in numbers):
        return _DASH
    # a pattern of zeros has no dashes to draw
    if numbers and not any(numbers):
        return _DASH
    return numbers


def _get_color(
    characteristics: DictionaryObject, key: str
) -> Optional[tuple[float, ...]]:
    """A color of `/MK`, or None when it is transparent or isn't a color."""
    numbers = _get_numbers(get_array(characteristics, key))
    if numbers is None or len(numbers) not in _FILL_COLOR:
        return None
    return numbers


def _fits_bounds(fit: DictionaryObject) -> bool:
    """Whether an icon fits the full bounds of its widget (`/IF/FB true`)."""
    value = get_entry(fit, FB)
    return isinstance(value, BooleanObject) and bool(value.value)


def _get_numbers(values: ArrayObject) -> Optional[tuple[float, ...]]:
    """The numbers of an array, or None if it holds anything else."""
    numbers = [_get_number(each.get_object()) for each in values]
    if any(each is None for each in numbers):
        return None
    return tuple(cast("float", each) for each in numbers)


def _get_number(value: object) -> Optional[float]:
    """A PDF number as a float, or None for anything else, such as a boolean."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _form(
    size: tuple[float, float],
    operations: list[bytes],
    xobject: tuple[str, IndirectObject],
    matrix: Optional[tuple[float, ...]] = None,
) -> StreamObject:
    """
    Builds a compressed Form XObject that paints with one named XObject.

    Args:
        size (tuple[float, float]): The width and height of its bounding box,
            from the origin.
        operations (list[bytes]): Its operations, one a line.
        xobject (tuple[str, IndirectObject]): The name its resources give
            the XObject, and the XObject.
        matrix (Optional[tuple[float, ...]]): Its matrix, or None for none.

    Returns:
        StreamObject: The Form XObject.
    """
    name, value = xobject
    form = StreamObject()
    form.set_data(_lines(operations))
    form[NameObject(PdfType)] = NameObject(XObject)
    form[NameObject(Subtype)] = NameObject(Form)
    form[NameObject(BBox)] = _array(0, 0, *size)
    if matrix is not None:
        form[NameObject(Matrix)] = _array(*matrix)
    form[NameObject(Resources)] = DictionaryObject(
        {NameObject(XObject): DictionaryObject({NameObject(name): value})}
    )
    return form.flate_encode()


def _array(*values: float) -> ArrayObject:
    """An array of numbers."""
    return ArrayObject(FloatObject(_format(each)) for each in values)


def _invoke(name: str) -> bytes:
    """An operation that paints the XObject with this name in the resources."""
    return name.encode("ascii") + b" Do"


def _join(*operands: float | bytes) -> bytes:
    """
    Writes an operation, its operands and then its operator, separated by spaces.

    Args:
        *operands (float | bytes): The numbers, which are rounded to six
            decimal places, and the operator, or several, as bytes.

    Returns:
        bytes: The operation.
    """
    return b" ".join(
        each if isinstance(each, bytes) else _format(each).encode("ascii")
        for each in operands
    )


def _format(value: float) -> str:
    """
    Writes a number as a PDF number, rounded to six decimal places.

    The number is formatted as a float, so a decimal context that the
    caller set, such as a lower precision, doesn't change it.

    Args:
        value (float): The number.

    Returns:
        str: The number, without trailing zeros or a decimal point after
            the last digit, and 0 for a negative number that rounds to it.
    """
    text = format(float(value), _NUMBER_FORMAT).rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _lines(operations: list[bytes]) -> bytes:
    """Content with one operation on each line."""
    return b"".join(each + b"\n" for each in operations)
