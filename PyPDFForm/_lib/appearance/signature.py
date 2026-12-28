"""
Builds the normal appearance of a signed signature field.

It shows who signed and when, in two lines of Helvetica: `Digitally signed
by` and the name of the certificate's subject, or `Digitally signed` when
there is no name or Helvetica can't show it, and `Date:` and the signing
time, with its offset from UTC. Like an image field's appearance, it paints
the widget's background and border and turns with the widget. The text
shrinks to fit inside the border, in the part of the widget that its page
shows, and is clipped to it. The appearance names only resources of its
own, so it doesn't change the form's or the page's.
"""

import unicodedata
from datetime import datetime, timedelta
from typing import NamedTuple

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject

from ..backends.pypdf.adapter import add_object, get_dictionary
from ..backends.reportlab.fonts import text_width
from ..core.constants import DEFAULT_FONT
from ..core.pdf_names import (
    AP,
    AS,
    BC,
    BG,
    MK,
    BaseFont,
    D,
    Encoding,
    Font,
    Helvetica,
    N,
    R,
    Subtype,
    Type1,
    WinAnsiEncoding,
)
from ..core.pdf_names import Type as PdfType
from .widget_box import (
    WidgetBox,
    build_form,
    get_color,
    get_painted_sides,
    get_widget_box,
    join,
    paint_background,
    paint_border,
    to_appearance_space,
)

# the name the appearance gives its font
_FONT_NAME = "/Helv"
# the text's largest and smallest font size; text that is still too long at
# the smallest is clipped
_LARGEST_SIZE = 12.0
_SMALLEST_SIZE = 4.0
# the distance between baselines and the height above the baseline of
# Helvetica's letters, in units of the font size
_LEADING = 1.2
_ASCENT = 0.718
# the encoding the text is written in, which is Python's name for the
# Windows code page that PDF's WinAnsiEncoding is
_CODEC = "cp1252"
# how much each of red, green and blue adds to a color's relative luminance,
# and the light that WCAG 2's contrast ratio adds to both colors it compares
_LUMINANCE = (0.2126, 0.7152, 0.0722)
_FLARE = 0.05

# a rectangle's left, bottom, right and top
_Box = tuple[float, float, float, float]


class _TextBoxes(NamedTuple):
    """
    Where a signature's appearance puts its text, in the appearance's space.

    Attributes:
        clip (_Box): The area the text is clipped to: inside the border that
            is painted, in the part of the widget that its page shows.
        room (_Box): The area the text is fitted into: twice as far inside
            each edge as the border painted along it, in that part, or the
            clip where that leaves no area.
    """

    clip: _Box
    room: _Box


def show_signature(
    writer: PdfWriter,
    widget: DictionaryObject,
    name: str | None,
    when: datetime,
    visible: _Box | None = None,
) -> None:
    """
    Gives a widget of a signature field the normal appearance of a signature.

    The appearance, owned by the writer, has the widget's size and rotation
    (`/MK/R`). It paints the widget's background (`/MK/BG`) and border
    (`/MK/BC` and `/BS`) as an image field's appearance does, and two lines
    of text inside them, which `get_signature_lines` gives. The text is
    clipped to the area that `get_text_area` gives: inside the border that
    is painted, as `get_painted_sides` measures it, in the part of the widget
    that its page shows. It is as large as fits, up to 12 points, twice as
    far inside each edge as the border painted along it, or anywhere in the
    clip where that leaves no room. A border that isn't painted, without a
    color, takes no room, and an underline (`/BS/S /U`) takes room only at
    the bottom. Below 4 points the text stays 4 points and is clipped. It is
    black, or white on a background that white contrasts with more, as
    `_get_text_color` chooses.

    The widget's other appearances, its rollover and down ones (`/AP/R` and
    `/AP/D`), are removed, and so is its appearance state (`/AS`), so a
    viewer shows only this one. Its `/AP` is replaced with a copy, since it
    can be shared with other widgets. Its other entries stay.

    Args:
        writer (PdfWriter): The writer that owns the widget.
        widget (DictionaryObject): The widget annotation.
        name (str | None): The name of the signer, or None without one.
        when (datetime): The signing time, with its time zone.
        visible (_Box | None): The part of the widget's rectangle that its
            page shows, as `get_text_area` takes it, or None for all of it.
            Defaults to None.
    """
    characteristics = get_dictionary(widget, MK) or DictionaryObject()
    box = get_widget_box(widget, characteristics)
    background = get_color(characteristics, BG)
    edge = get_color(characteristics, BC)
    operations = (
        paint_background(background, *box.size)
        + paint_border(box.style, edge, background, box.border, box.size)
        + _paint_text(
            get_signature_lines(name, when),
            _get_text_boxes(box, edge, visible),
            _get_text_color(background),
        )
    )
    font = DictionaryObject(
        {
            NameObject(PdfType): NameObject(Font),
            NameObject(Subtype): NameObject(Type1),
            NameObject(BaseFont): NameObject(Helvetica),
            NameObject(Encoding): NameObject(WinAnsiEncoding),
        }
    )
    resources = DictionaryObject(
        {NameObject(Font): DictionaryObject({NameObject(_FONT_NAME): font})}
    )
    appearance = build_form(box.size, operations, resources, box.rotation)

    appearances = DictionaryObject(get_dictionary(widget, AP) or {})
    for each in (R, D):
        appearances.pop(each, None)
    appearances[NameObject(N)] = add_object(writer, appearance)
    widget[NameObject(AP)] = appearances
    widget.pop(AS, None)


def get_text_area(
    widget: DictionaryObject, visible: _Box | None = None
) -> tuple[float, float, float, float]:
    """
    Gives the area that `show_signature` clips a widget's text to.

    It is inside the border that the appearance paints, in the part of the
    widget that its page shows, in the appearance's space, which the
    widget's rotation turns. When it has no area, no text can be seen.

    Args:
        widget (DictionaryObject): The widget annotation.
        visible (_Box | None): The left, bottom, right and top of the part
            of the widget's rectangle that its page shows, from the
            rectangle's lower left corner, or None for all of it. Defaults
            to None.

    Returns:
        tuple[float, float, float, float]: The x and y of its lower left
            corner, its width and its height, which is 0 or less when there
            is no area.
    """
    characteristics = get_dictionary(widget, MK) or DictionaryObject()
    box = get_widget_box(widget, characteristics)
    clip = _get_text_boxes(box, get_color(characteristics, BC), visible).clip
    return _to_area(clip)


def get_signature_lines(name: str | None, when: datetime) -> list[str]:
    """
    Gives the lines of text that a signature's appearance shows.

    The first is `Digitally signed by` and the name, or `Digitally signed`
    when there is no name or Helvetica can't show it: when it has a
    character outside WinAnsiEncoding or a control or format character, or
    only white space. The second is `Date:` and the time, as in
    `Date: 2026-12-28 14:05:09 -06:00`.

    Args:
        name (str | None): The name of the signer, or None without one.
        when (datetime): The signing time, with its time zone.

    Returns:
        list[str]: The two lines.
    """
    signer = "Digitally signed"
    if name is not None and _can_show(name):
        signer += f" by {name}"
    return [signer, f"Date: {when:%Y-%m-%d %H:%M:%S} {format_utc_offset(when, ':')}"]


def format_utc_offset(when: datetime, separator: str, after: str = "") -> str:
    """
    Writes a time's offset from UTC, as `-06:00` or, for PDF dates, `-06'00'`.

    Args:
        when (datetime): The time, with its time zone.
        separator (str): What separates the hours from the minutes.
        after (str): What follows the minutes. Defaults to nothing.

    Returns:
        str: The sign, the hours and the minutes, seconds left out.
    """
    offset = when.utcoffset() or timedelta()
    sign = "-" if offset < timedelta() else "+"
    hours, minutes = divmod(int(abs(offset).total_seconds()) // 60, 60)
    return f"{sign}{hours:02d}{separator}{minutes:02d}{after}"


def _can_show(name: str) -> bool:
    """
    Checks whether Helvetica can show a name.

    Args:
        name (str): The name.

    Returns:
        bool: True if each character is in WinAnsiEncoding and none is a
            control or format character, and not all are white space.
    """
    try:
        name.encode(_CODEC)
    except UnicodeEncodeError:
        return False
    return bool(name.strip()) and not any(
        unicodedata.category(each).startswith("C") for each in name
    )


def _get_text_color(background: tuple[float, ...] | None) -> float:
    """
    Chooses black or white text, whichever contrasts more with a background.

    The contrast is WCAG 2's ratio of relative luminances. A gray or CMYK
    background is read as the sRGB color it shows on a screen, and a
    missing one as white, the page's usual color.

    Args:
        background (tuple[float, ...] | None): The background (`/MK/BG`),
            with 1, 3 or 4 components, or None without one.

    Returns:
        float: The gray level of the text: 0 for black, 1 for white.
    """
    if background is None:
        return 0.0
    values = [min(max(each, 0.0), 1.0) for each in background]
    if len(values) == 1:
        values *= 3
    elif len(values) == 4:
        cyan, magenta, yellow, black = values
        values = [(1 - each) * (1 - black) for each in (cyan, magenta, yellow)]
    linear = [
        each / 12.92 if each <= 0.04045 else ((each + 0.055) / 1.055) ** 2.4
        for each in values
    ]
    luminance = sum(
        weight * each for weight, each in zip(_LUMINANCE, linear, strict=True)
    )
    on_white = (1 + _FLARE) / (luminance + _FLARE)
    on_black = (luminance + _FLARE) / _FLARE
    return 1.0 if on_white > on_black else 0.0


def _get_text_boxes(
    box: WidgetBox, edge: tuple[float, ...] | None, visible: _Box | None
) -> _TextBoxes:
    """
    Gives where a signature's appearance puts its text.

    Args:
        box (WidgetBox): The box of the widget's appearance.
        edge (tuple[float, ...] | None): The border color (`/MK/BC`), or
            None for no border.
        visible (_Box | None): The part of the widget's rectangle that its
            page shows, from the rectangle's lower left corner, or None for
            all of it.

    Returns:
        _TextBoxes: The clip and the room for the text.
    """
    width, height = box.size
    shown = (
        (0.0, 0.0, width, height)
        if visible is None
        else to_appearance_space(box, visible)
    )
    left, bottom, right, top = get_painted_sides(box.style, edge, box.border)
    clip = _intersect((left, bottom, width - right, height - top), shown)
    room = _intersect(
        (2 * left, 2 * bottom, width - 2 * right, height - 2 * top), shown
    )
    _, _, room_width, room_height = _to_area(room)
    if room_width <= 0 or room_height <= 0:
        room = clip
    return _TextBoxes(clip, room)


def _intersect(box: _Box, other: _Box) -> _Box:
    """The part of a rectangle inside another, which has no area if none is."""
    return (
        max(box[0], other[0]),
        max(box[1], other[1]),
        min(box[2], other[2]),
        min(box[3], other[3]),
    )


def _to_area(box: _Box) -> tuple[float, float, float, float]:
    """A rectangle's lower left corner, width and height."""
    left, bottom, right, top = box
    return left, bottom, right - left, top - bottom


def _paint_text(lines: list[str], boxes: _TextBoxes, color: float) -> list[bytes]:
    """
    Paints lines of text inside a widget's border, centered vertically.

    Args:
        lines (list[str]): The lines, which Helvetica can show.
        boxes (_TextBoxes): The clip and the room for the text.
        color (float): The gray level of the text, 0 for black.

    Returns:
        list[bytes]: The operations.
    """
    x, y, room_width, room_height = _to_area(boxes.room)
    widest = max(text_width(line, DEFAULT_FONT, 1) for line in lines)
    font_size = max(
        _SMALLEST_SIZE,
        min(
            _LARGEST_SIZE,
            room_width / widest,
            room_height / (len(lines) * _LEADING),
        ),
    )
    leading = font_size * _LEADING
    # the block of lines is centered, and each line's letters are centered
    # in its line
    top = y + (room_height + len(lines) * leading) / 2
    baseline = top - (leading + _ASCENT * font_size) / 2
    operations = [
        b"q",
        join(*_to_area(boxes.clip), b"re W n"),
        b"BT",
        _FONT_NAME.encode("ascii") + b" " + join(font_size, b"Tf"),
        join(color, b"g"),
        join(leading, b"TL"),
        join(x, baseline, b"Td"),
    ]
    for index, line in enumerate(lines):
        text = b"<" + line.encode(_CODEC).hex().encode("ascii") + b">"
        operations.append(text + (b" Tj" if index == 0 else b" '"))
    operations += [b"ET", b"Q"]
    return operations
