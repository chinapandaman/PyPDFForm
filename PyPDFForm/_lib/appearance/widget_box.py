"""
Paints the box of a widget's appearance: its background and border, turned
as the widget is.

An appearance that PyPDFForm draws for a widget, such as an image field's or
a signed signature field's, is a Form XObject the size of the widget. It
paints the widget's background (`/MK/BG`) and border (`/MK/BC` and `/BS`) as
Acrobat does, and turns with the widget (`/MK/R`). These functions read those
entries, write the operations that paint them and build the Form XObject.
"""

from typing import NamedTuple, cast

from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    StreamObject,
)

from ..backends.pypdf.adapter import get_array, get_dictionary, get_entry, get_name
from ..core.errors import UnsupportedFeatureValueError
from ..core.pdf_names import (
    BS,
    KEY_I,
    B,
    BBox,
    D,
    Form,
    Matrix,
    R,
    Resources,
    S,
    Subtype,
    U,
    W,
    XObject,
)
from ..core.pdf_names import Type as PdfType
from ..pdf.fields.properties import get_field_rect

# the format of the numbers an appearance writes: six decimal places, enough
# to scale an icon thousands of pixels wide to a fraction of a point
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

# a rectangle's left, bottom, right and top
Box = tuple[float, float, float, float]


class WidgetBox(NamedTuple):
    """
    The box that a widget's appearance draws in.

    Attributes:
        rotation (int): The widget's rotation (`/MK/R`), a multiple of 90.
        size (tuple[float, float]): The appearance's width and height: the
            widget's, swapped when it is turned by 90 or 270 degrees.
        style (DictionaryObject): The border style (`/BS`), empty without one.
        border (float): The border width (`/BS/W`).
    """

    rotation: int
    size: tuple[float, float]
    style: DictionaryObject
    border: float


def get_widget_box(
    widget: DictionaryObject, characteristics: DictionaryObject
) -> WidgetBox:
    """
    Reads the box that a widget's appearance draws in.

    Args:
        widget (DictionaryObject): The widget annotation.
        characteristics (DictionaryObject): Its appearance characteristics
            (`/MK`), empty without them.

    Returns:
        WidgetBox: The box.
    """
    rotation = _get_rotation(characteristics)
    width, height = _get_size(widget)
    if rotation in (90, 270):
        width, height = height, width
    style = get_dictionary(widget, BS) or DictionaryObject()
    return WidgetBox(rotation, (width, height), style, _get_border_width(style))


def get_border_inset(style: DictionaryObject, border: float) -> float:
    """
    How far inside a widget's edges its border ends.

    A beveled or inset border counts twice, for its edges inside it.

    Args:
        style (DictionaryObject): The border style (`/BS`).
        border (float): The border width, as `get_border_width` gives it.

    Returns:
        float: The distance from each edge.
    """
    return 2 * border if _get_border_style(style) in _BEVELS else border


def get_painted_sides(
    style: DictionaryObject, color: tuple[float, ...] | None, border: float
) -> tuple[float, float, float, float]:
    """
    How far inside each edge of a widget the border that `paint_border` paints ends.

    An underline (`/BS/S /U`) is painted along the bottom edge only. Another
    border is painted along every edge, as far inside it as
    `get_border_inset` says.

    Args:
        style (DictionaryObject): The border style (`/BS`).
        color (tuple[float, ...] | None): The border color, or None for no
            border.
        border (float): The border width, as `get_border_width` gives it.

    Returns:
        tuple[float, float, float, float]: The distances from the left,
            bottom, right and top edges of the appearance, each 0 where no
            border is painted, as without a color or a width.
    """
    # the border that paint_border paints
    if color is None or border <= 0:
        return 0.0, 0.0, 0.0, 0.0
    if _get_border_style(style) == U:
        return 0.0, border, 0.0, 0.0
    inset = get_border_inset(style, border)
    return inset, inset, inset, inset


def to_appearance_space(box: WidgetBox, area: Box) -> Box:
    """
    Maps an area of a widget's rectangle into the space of its appearance.

    A viewer turns the appearance by its rotation (`/MK/R`) and moves it onto
    the rectangle, so an area of the rectangle is in another part of the
    appearance when the widget is turned.

    Args:
        box (WidgetBox): The box of the widget's appearance.
        area (Box): The area, from the lower left corner of the widget's
            rectangle.

    Returns:
        Box: The area in the appearance's space.
    """
    a, b, c, d, _, _ = _ROTATIONS[box.rotation]
    width, height = box.size
    # the turned appearance, whose lower left corner the viewer moves onto
    # the rectangle's
    turned = [(a * x + c * y, b * x + d * y) for x in (0, width) for y in (0, height)]
    shift_x, shift_y = min(x for x, _ in turned), min(y for _, y in turned)
    left, bottom, right, top = area
    # a rotation is turned back by its transpose
    corners = [
        (a * (x + shift_x) + b * (y + shift_y), c * (x + shift_x) + d * (y + shift_y))
        for x in (left, right)
        for y in (bottom, top)
    ]
    xs, ys = [x for x, _ in corners], [y for _, y in corners]
    return min(xs), min(ys), max(xs), max(ys)


def intersect(box: Box, other: Box) -> Box:
    """The part of a rectangle inside another, which has no area if none is."""
    return (
        max(box[0], other[0]),
        max(box[1], other[1]),
        min(box[2], other[2]),
        min(box[3], other[3]),
    )


def has_area(box: Box) -> bool:
    """Whether a rectangle has an area: its right is past its left, its top above its bottom."""
    return box[2] > box[0] and box[3] > box[1]


def get_color(characteristics: DictionaryObject, key: str) -> tuple[float, ...] | None:
    """A color of `/MK`, or None when it is transparent or isn't a color."""
    numbers = _get_numbers(get_array(characteristics, key))
    if numbers is None or len(numbers) not in _FILL_COLOR:
        return None
    return numbers


def paint_background(
    color: tuple[float, ...] | None, width: float, height: float
) -> list[bytes]:
    """Fill the widget with its background color, if it has one."""
    if color is None:
        return []
    return [
        b"q",
        join(*color, _FILL_COLOR[len(color)]),
        join(0, 0, width, height, b"re f"),
        b"Q",
    ]


def paint_border(
    style: DictionaryObject,
    color: tuple[float, ...] | None,
    background: tuple[float, ...] | None,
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
        color (tuple[float, ...] | None): The border color, or None for no
            border.
        background (tuple[float, ...] | None): The background color, or
            None for no background.
        border (float): The border width.
        size (tuple[float, float]): The width and height of the appearance.

    Returns:
        list[bytes]: The operations.
    """
    # the border that get_painted_sides measures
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
            join(*light, _FILL_COLOR[len(light)]),
            join(outer, outer, b"m", outer, top, b"l", right, top, b"l"),
            join(inner_right, inner_top, b"l", inner, inner_top, b"l"),
            join(inner, inner, b"l f"),
            join(*dark, _FILL_COLOR[len(dark)]),
            join(right, top, b"m", right, outer, b"l", outer, outer, b"l"),
            join(inner, inner, b"l", inner_right, inner, b"l"),
            join(inner_right, inner_top, b"l f"),
            b"Q",
        ]
    operations += [b"q", join(*color, _STROKE_COLOR[len(color)]), join(border, b"w")]
    if kind == D:
        dash = _get_dash(style)
        operations.append(b"[" + join(*dash) + b"] 0 d")
    if kind == U:
        operations.append(join(0, half, b"m", width, half, b"l S"))
    else:
        operations.append(join(half, half, width - border, height - border, b"re S"))
    operations.append(b"Q")
    return operations


def build_form(
    size: tuple[float, float],
    operations: list[bytes],
    resources: DictionaryObject,
    rotation: int | None = None,
) -> StreamObject:
    """
    Builds a compressed Form XObject.

    Args:
        size (tuple[float, float]): The width and height of its bounding box,
            from the origin.
        operations (list[bytes]): Its operations, one a line.
        resources (DictionaryObject): Its resources.
        rotation (int | None): The rotation of its widget, as `get_rotation`
            gives it, which its matrix turns it by, or None for no matrix.
            Defaults to None.

    Returns:
        StreamObject: The Form XObject.
    """
    form = StreamObject()
    form.set_data(b"".join(each + b"\n" for each in operations))
    form[NameObject(PdfType)] = NameObject(XObject)
    form[NameObject(Subtype)] = NameObject(Form)
    form[NameObject(BBox)] = _array(0, 0, *size)
    if rotation is not None:
        form[NameObject(Matrix)] = _array(*_ROTATIONS[rotation])
    form[NameObject(Resources)] = resources
    return form.flate_encode()


def join(*operands: float | bytes) -> bytes:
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
    kind: str, background: tuple[float, ...] | None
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


def _get_numbers(values: ArrayObject) -> tuple[float, ...] | None:
    """The numbers of an array, or None if it holds anything else."""
    numbers = [_get_number(each.get_object()) for each in values]
    if any(each is None for each in numbers):
        return None
    return tuple(cast("float", each) for each in numbers)


def _get_number(value: object) -> float | None:
    """A PDF number as a float, or None for anything else, such as a boolean."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _array(*values: float) -> ArrayObject:
    """An array of numbers."""
    return ArrayObject(FloatObject(_format(each)) for each in values)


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
