"""Generate the appearances of the text fields and dropdowns that need one."""

from collections.abc import Mapping
from typing import NamedTuple, cast

from pikepdf import (
    Annotation,
    Dictionary,
    Name,
    Pdf,
    PikepdfError,
    Stream,
    parse_content_stream,
)

from ...backends.pikepdf import copy_dictionary, open_pdf, save_pdf
from ...core.pdf_names import AcroForm, Ch, Font, Resources, Tx
from ..unicode_font import EmbeddedFonts, generated_characters
from .drawing import (
    copy_stream,
    draw_spliced,
    draw_text,
    get_shown_appearance,
    set_shown_appearance,
)
from .fonts import CharacterMap, decode_operands, follow_font

# the position of a widget: its page's index and its index in the page's /Annots
Position = tuple[int, int]


class ShownText(NamedTuple):
    """
    What a text field or dropdown widget shows, for drawing its appearance.

    Attributes:
        text (str | None): The text it shows, or None when that isn't known.
        flags (int): The field flags (`/Ff`) of the field it belongs to, as
            `get_field_flags` reads them, which drawing uses instead of the
            flags of qpdf's `AcroFormField`: for a separate widget with flags
            of its own, those are the widget's.
    """

    text: str | None
    flags: int


_SHOW_OPERATORS = {"Tj", "TJ", "'", '"'}
# the operators that save, restore or change the font in use
_FONT_STATE_OPERATORS = {"q", "Q", "Tf", "gs"}
_UNCLEAR_OPERATORS = {"Do", "BI", "INLINE IMAGE", "sh"}


def generate_appearances(
    data: bytes, shown: Mapping[Position, ShownText]
) -> tuple[bytes, frozenset[Position]]:
    """
    Generates the appearances of the widgets that need one.

    Each widget in `shown` is a text field or dropdown, with the text it
    shows, or None when that isn't known, and its field's flags, as
    `ShownText` describes. One is drawn when it shows some text and no
    appearance stream, or when the stream it shows, as `get_shown_appearance`
    gets it, shows other text, as `_needs_drawing` describes, such as an
    appearance whose value `clear_variable_text` emptied. Other appearances
    are kept as they are.
    PyPDFForm draws multiline text and text outside WinAnsi, as `draw_text`
    describes, and qpdf draws the others, as `draw_spliced` describes. A
    dropdown is drawn with the text it shows, instead of its value.
    `/NeedAppearances` is removed, as qpdf removes it after drawing.

    Args:
        data (bytes): The PDF.
        shown (Mapping[Position, ShownText]): The text each text field or
            dropdown widget shows, and its field's flags, by position.

    Returns:
        tuple[bytes, frozenset[Position]]: The PDF and the positions of the
            widgets qpdf drew.
    """
    with open_pdf(data) as pdf:
        form = pdf.acroform
        acroform = pdf.Root.get(AcroForm)
        fonts = EmbeddedFonts()
        drawn = set()
        for position, (text, flags) in shown.items():
            page_index, index = position
            annot = cast("Dictionary", pdf.pages[page_index].obj.Annots[index])
            field = form.get_field_for_annotation(Annotation(annot))
            # qpdf reads the field type as `get_widget_type` does, and as none
            # for a widget it can't find a field for
            redraw = field.field_type in (Tx, Ch) and _needs_drawing(
                annot, text, acroform
            )
            if (
                redraw
                and not draw_text(pdf, field, annot, text, flags, acroform, fonts)
                and draw_spliced(pdf, field, annot, text, flags, acroform)
            ):
                drawn.add(position)
            # Clearing a value can leave an empty section that needs no drawing.
            if redraw or text == "":
                _drop_unused_fonts(pdf, annot)
        if isinstance(acroform, Dictionary) and "/NeedAppearances" in acroform:
            del acroform["/NeedAppearances"]
        return save_pdf(pdf), frozenset(drawn)


def _drop_unused_fonts(pdf: Pdf, annot: Dictionary) -> None:
    """
    Remove obsolete character maps without changing shared resources or decoration.

    A generated font's `/ToUnicode` map would otherwise reveal replaced or cleared text.
    """
    normal = get_shown_appearance(annot)
    resources = normal.get(Resources) if normal is not None else None
    fonts = resources.get(Font) if isinstance(resources, Dictionary) else None
    if normal is None or not isinstance(fonts, Dictionary):
        return
    candidates = {name for name in set(fonts.keys()) if name.startswith("/Uni")}
    if not candidates:
        return
    try:
        for operands, _operator in parse_content_stream(normal, "Tf"):
            if operands:
                candidates.discard(str(operands[0]))
    except (PikepdfError, ValueError):
        return
    obsolete = [
        name for name in candidates if generated_characters(fonts[name]) is not None
    ]
    if obsolete:
        kept = copy_dictionary(fonts)
        for name in obsolete:
            del kept[name]
        copy = copy_stream(pdf, normal, normal.read_bytes())
        copy[Resources] = copy_dictionary(resources)
        copy[Resources][Font] = kept
        set_shown_appearance(annot, copy)


def _needs_drawing(annot: Dictionary, text: str | None, acroform: object) -> bool:
    """
    Checks whether the appearance a widget shows is missing or shows other text.

    The appearance is the stream the widget shows, as `get_shown_appearance`
    gets it. A widget that shows none needs one unless it shows no text, so
    PDF viewers keep drawing an empty field. An appearance is kept when the
    text it shows can't be compared, because the widget's text isn't known
    or `_get_drawn_text` can't read it. Otherwise it is drawn again when its
    text differs, ignoring whitespace, including an appearance that shows no
    text for a field that shows some.

    Args:
        annot (Dictionary): The widget annotation.
        text (str | None): The text the widget shows, or None.
        acroform (object): The AcroForm dictionary, for its fonts.

    Returns:
        bool: True if the widget should be drawn.
    """
    normal = get_shown_appearance(annot)
    if normal is None:
        return text != ""
    drawn = _get_drawn_text(normal, acroform)
    if text is None or drawn is None:
        return False
    return "".join(text.split()) != "".join(drawn.split())


def _get_drawn_text(normal: Stream, acroform: object) -> str | None:
    """
    Reads the text an appearance shows in its variable text sections.

    A section is marked `/Tx BMC ... EMC`, and the text of each is read. An
    appearance without one is read whole. The font is followed from the
    start of the stream, since a font set before a section is still in use
    in it, and `Q` restores the font `q` saved.

    Args:
        normal (Stream): The stream a widget shows.
        acroform (object): The AcroForm dictionary, for its fonts.

    Returns:
        str | None: The text, empty for an appearance that shows none, or
            None when it can't be parsed, draws images, XObjects or shading
            there, has an operand of the wrong type for showing text in an
            array, or shows text without a font, in a font it doesn't know,
            as `find_font`, `get_characters` and `fonts._sets_font` describe, or
            in codes whose characters aren't known.
    """
    try:
        operations = list(parse_content_stream(normal))
    except (PikepdfError, ValueError):
        return None

    inside = _find_variable_texts(operations)
    parts: list[str] = []
    characters: CharacterMap | None = None
    saved: list[CharacterMap | None] = []
    for index, instruction in enumerate(operations):
        operator, operands = str(instruction.operator), instruction.operands
        if operator in _FONT_STATE_OPERATORS:
            characters = follow_font(normal, acroform, instruction, characters, saved)
        elif not inside[index]:
            continue
        elif operator in _UNCLEAR_OPERATORS:
            return None
        elif operator in _SHOW_OPERATORS and operands:
            text = decode_operands(characters, instruction)
            if text is None:
                return None
            parts.append(text)
    return " ".join(parts)


def _find_variable_texts(operations: list) -> list[bool]:
    """
    Finds the operations in the variable text sections of a parsed appearance.

    Args:
        operations (list): The appearance's content stream operations.

    Returns:
        list[bool]: Whether each operation is in a section, between a `/Tx
            BMC` and its matching `EMC` or the end of the stream when it has
            none. Every operation of an appearance without a section is in
            one, so all of it is read.
    """
    inside, depth, found = [False] * len(operations), 0, False
    for index, (operands, operator) in enumerate(operations):
        name = str(operator)
        if depth:
            depth += name in ("BMC", "BDC")
            depth -= name == "EMC"
            inside[index] = depth > 0
        elif name == "BMC" and operands and operands[0] == Name.Tx:
            depth, found = 1, True
    return inside if found else [True] * len(operations)
