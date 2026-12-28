"""
Builds the normal appearance of a signed signature field.

It shows who signed and when, in two lines of Helvetica: `Digitally signed
by` and the name of the certificate's subject, or `Digitally signed` when
there is no name or Helvetica can't show it, and `Date:` and the signing
time, with its offset from UTC. Like an image field's appearance, it paints
the widget's background and border and turns with the widget. The text
shrinks to fit inside the border and is clipped to it. The appearance names
only resources of its own, so it doesn't change the form's or the page's.
"""

import unicodedata
from datetime import datetime, timedelta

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
    build_form,
    get_border_inset,
    get_color,
    get_widget_box,
    join,
    paint_background,
    paint_border,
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


def show_signature(
    writer: PdfWriter, widget: DictionaryObject, name: str | None, when: datetime
) -> None:
    """
    Gives a widget of a signature field the normal appearance of a signature.

    The appearance, owned by the writer, has the widget's size and rotation
    (`/MK/R`). It paints the widget's background (`/MK/BG`) and border
    (`/MK/BC` and `/BS`) as an image field's appearance does, and two lines
    of text inside them, which `get_signature_lines` gives. The text is as
    large as fits, up to 12 points, starting twice the border's inset, as
    `get_border_inset` gives it, inside the edges, or the inset where that
    leaves no room, and it is clipped to the inset. Below 4 points it stays
    4 points and is clipped.

    The widget's other appearances, its rollover and down ones (`/AP/R` and
    `/AP/D`), are removed, and so is its appearance state (`/AS`), so a
    viewer shows only this one. Its `/AP` is replaced with a copy, since it
    can be shared with other widgets. Its other entries stay.

    Args:
        writer (PdfWriter): The writer that owns the widget.
        widget (DictionaryObject): The widget annotation.
        name (str | None): The name of the signer, or None without one.
        when (datetime): The signing time, with its time zone.
    """
    characteristics = get_dictionary(widget, MK) or DictionaryObject()
    box = get_widget_box(widget, characteristics)
    background = get_color(characteristics, BG)
    operations = (
        paint_background(background, *box.size)
        + paint_border(
            box.style, get_color(characteristics, BC), background, box.border, box.size
        )
        + _paint_text(
            get_signature_lines(name, when),
            box.size,
            get_border_inset(box.style, box.border),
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


def _paint_text(
    lines: list[str], size: tuple[float, float], inset: float
) -> list[bytes]:
    """
    Paints lines of text inside a widget's border, centered vertically.

    Args:
        lines (list[str]): The lines, which Helvetica can show.
        size (tuple[float, float]): The width and height of the appearance.
        inset (float): How far inside the edges the border ends.

    Returns:
        list[bytes]: The operations.
    """
    width, height = size
    clip = (inset, inset, width - 2 * inset, height - 2 * inset)
    x, y, room_width, room_height = (
        2 * inset,
        2 * inset,
        width - 4 * inset,
        height - 4 * inset,
    )
    if room_width <= 0 or room_height <= 0:
        x, y, room_width, room_height = clip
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
        join(*clip, b"re W n"),
        b"BT",
        _FONT_NAME.encode("ascii") + b" " + join(font_size, b"Tf"),
        b"0 g",
        join(leading, b"TL"),
        join(x, baseline, b"Td"),
    ]
    for index, line in enumerate(lines):
        text = b"<" + line.encode(_CODEC).hex().encode("ascii") + b">"
        operations.append(text + (b" Tj" if index == 0 else b" '"))
    operations += [b"ET", b"Q"]
    return operations
