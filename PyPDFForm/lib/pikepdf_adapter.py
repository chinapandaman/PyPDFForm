# -*- coding: utf-8 -*-
"""Own qpdf documents, their serialization and appearance generation."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from io import BytesIO
from typing import Optional
from warnings import catch_warnings, filterwarnings

from fontTools.agl import toUnicode
from fontTools.encodings.StandardEncoding import StandardEncoding
from pikepdf import (
    AcroFormField,
    Annotation,
    Array,
    Dictionary,
    Name,
    PasswordError,
    Pdf,
    PdfError,
    PikepdfError,
    Stream,
    String,
    parse_content_stream,
)

from .constants import (
    AP,
    DR,
    BaseFont,
    Ch,
    DecodeParms,
    Encoding,
    ExtGState,
    Filter,
    Flags,
    Font,
    FontDescriptor,
    Length,
    N,
    Resources,
    Subtype,
    Tx,
    V,
)
from .content_section import empty_variable_text
from .errors import OutputError, UnsupportedFeatureError, translate


@contextmanager
def open_pdf(data: bytes) -> Iterator[Pdf]:
    """Keep lazy reads inside the document lifetime and translate parse failures."""
    try:
        with Pdf.open(BytesIO(data)) as pdf, catch_warnings():
            # Handled by share_inline_fields and sync_acroform_fields.
            filterwarnings("ignore", message=".*/AcroForm.*")
            yield pdf
    except (PdfError, PasswordError) as error:
        if isinstance(error, OutputError):
            raise
        raise translate(
            UnsupportedFeatureError, error, f"Cannot process PDF: {error}"
        ) from error


def save_pdf(pdf: Pdf, *, fix_metadata_version: bool = True) -> bytes:
    """Serialize before closing the document that owns its objects."""
    with BytesIO() as buffer:
        try:
            pdf.save(
                buffer, deterministic_id=True, fix_metadata_version=fix_metadata_version
            )
        except PdfError as error:
            raise translate(OutputError, error, f"Cannot write PDF: {error}") from error
        return buffer.getvalue()


def decrypt(pdf: bytes) -> bytes:
    """
    Decrypts a PDF with pikepdf, which opens it with the empty password.

    pikepdf leaves the parts that the spec says aren't encrypted as they are,
    so pypdf can read the result without scrambling them. The XMP metadata
    keeps the PDF version it states.

    Args:
        pdf (bytes): The encrypted PDF.

    Returns:
        bytes: The same PDF, without encryption.
    """
    with open_pdf(pdf) as file:
        return save_pdf(file, fix_metadata_version=False)


# the position of a widget: its page's index and its index in the page's /Annots
Position = tuple[int, int]

# the character of each code from 0 to 255 in the simple font encodings a
# drawing's text is read in, empty for a code whose character isn't known
_ENCODINGS = {
    name: tuple(bytes(range(256)).decode(codec, "replace"))
    for name, codec in (
        ("/WinAnsiEncoding", "cp1252"),
        ("/MacRomanEncoding", "mac_roman"),
    )
}
_STANDARD_ENCODING = tuple(toUnicode(name) for name in StandardEncoding)
_PRINTABLE_ASCII = tuple(chr(code) if 32 <= code < 127 else "" for code in range(256))
_NO_CHARACTERS = ("",) * 256
# the standard Type 1 fonts whose built-in encoding is the standard encoding
_STANDARD_FONTS = {
    f"/{family}{style}"
    for family, styles in (
        ("Helvetica", ("", "-Bold", "-Oblique", "-BoldOblique")),
        ("Courier", ("", "-Bold", "-Oblique", "-BoldOblique")),
        ("Times", ("-Roman", "-Bold", "-Italic", "-BoldItalic")),
    )
    for style in styles
}
_SYMBOLIC_FONTS = {"/Symbol", "/ZapfDingbats"}
_SYMBOLIC_FLAG = 4
_SHOW_OPERATORS = {"Tj", "TJ", "'", '"'}
_UNCLEAR_OPERATORS = {"Do", "BI", "INLINE IMAGE", "sh"}


def generate_appearances(
    data: bytes, shown: Mapping[Position, Optional[str]]
) -> tuple[bytes, frozenset[Position]]:
    """
    Generates the appearances of the widgets that need one.

    Each widget in `shown` is a text field or dropdown, with the text it
    shows, or None when that isn't known. qpdf draws one when it has no
    normal appearance and shows some text, or when its appearance shows
    other text, as `_needs_drawing` describes, such as an appearance whose
    value `clear_variable_text` emptied. Other appearances are kept as they
    are. The value an appearance already draws is emptied first, as
    `_empty_drawn_value` describes. A dropdown is drawn with the text it
    shows, instead of its value. `/NeedAppearances` is removed, as qpdf
    removes it after drawing.

    Args:
        data (bytes): The PDF.
        shown (Mapping[Position, Optional[str]]): The text each text field or
            dropdown widget shows, by position.

    Returns:
        tuple[bytes, frozenset[Position]]: The PDF and the positions of the
            widgets qpdf drew.
    """
    with open_pdf(data) as pdf:
        form = pdf.acroform
        acroform = pdf.Root.get("/AcroForm")
        drawn = set()
        for position, text in shown.items():
            page_index, index = position
            annot = pdf.pages[page_index].obj.Annots[index]
            field = form.get_field_for_annotation(Annotation(annot))
            # qpdf reads the field type as `get_widget_type` does, and as none
            # for a widget it can't find a field for
            if field.field_type in (Tx, Ch) and _needs_drawing(annot, text, acroform):
                _empty_drawn_value(pdf, annot)
                _draw(field, Annotation(annot), text)
                drawn.add(position)
        if isinstance(acroform, Dictionary) and "/NeedAppearances" in acroform:
            del acroform["/NeedAppearances"]
        return save_pdf(pdf), frozenset(drawn)


def _empty_drawn_value(pdf: Pdf, annot: Dictionary) -> None:
    """
    Empties the value a widget's appearance draws, before qpdf draws it again.

    qpdf draws the value in place of the appearance's variable text section
    up to its first `EMC`, even one that ends marked content nested in it,
    and after an appearance without the section, even in a comment that
    ends it. So the widget gets a copy of its appearance that
    `empty_variable_text` emptied, when that changes it, keeping the
    stream's dictionary and the appearance other widgets share. An
    appearance without the section that can draw a value is removed, as
    `clear_variable_text` removes it.

    Args:
        pdf (Pdf): The PDF, for the copy.
        annot (Dictionary): The widget annotation, whose appearance, if it
            has one, `_needs_drawing` could read.
    """
    normal = _get_normal_appearance(annot)
    if normal is None:
        return
    # `_needs_drawing` read the stream, so it can be decoded
    data = normal.read_bytes()
    emptied = empty_variable_text(data)
    if emptied is None:
        del annot[AP]
    elif emptied != data:
        copy = pdf.make_stream(emptied)
        for key, value in normal.stream_dict.items():
            if key not in (Length, Filter, DecodeParms):
                copy[key] = value
        appearance = Dictionary(annot[AP])
        appearance[N] = copy
        annot[AP] = appearance


def _draw(field: AcroFormField, annotation: Annotation, text: Optional[str]) -> None:
    """
    Draws a widget with qpdf, with a temporary value of the text it shows.

    qpdf draws a value in a stream as empty text and a dropdown's value
    instead of its displayed text, so the field gets the stream's text or
    the displayed text as a string while qpdf draws it. A stream qpdf can't
    decode stays, so it draws empty text. The field's own value is restored
    afterwards, or removed when it was inherited.

    Args:
        field (AcroFormField): The field the widget belongs to.
        annotation (Annotation): The widget.
        text (Optional[str]): The text the widget shows, or None.
    """
    owner = field.obj
    original = owner.get(V)
    value = field.value
    temporary = None
    if isinstance(value, Stream):
        with suppress(PikepdfError, ValueError):
            temporary = String(value.read_bytes())
    elif field.is_choice and text is not None and str(value) != text:
        temporary = String(text)

    if temporary is not None:
        owner[V] = temporary
    try:
        field.generate_appearance(annotation)
    finally:
        if temporary is not None:
            if original is None:
                del owner[V]
            else:
                owner[V] = original


def _needs_drawing(annot: Dictionary, text: Optional[str], acroform: object) -> bool:
    """
    Checks whether a widget's appearance is missing or shows other text.

    A widget without a normal appearance needs one unless it shows no text,
    so PDF viewers keep drawing an empty field. An appearance is kept when
    the text it shows can't be compared, because the widget's text isn't
    known or `_get_drawn_text` can't read it. Otherwise it is drawn again
    when its text differs, ignoring whitespace, including an appearance
    that shows no text for a field that shows some.

    Args:
        annot (Dictionary): The widget annotation.
        text (Optional[str]): The text the widget shows, or None.
        acroform (object): The AcroForm dictionary, for its fonts.

    Returns:
        bool: True if qpdf should draw the widget.
    """
    normal = _get_normal_appearance(annot)
    if normal is None:
        return text != ""
    drawn = _get_drawn_text(normal, acroform)
    if text is None or drawn is None:
        return False
    return "".join(text.split()) != "".join(drawn.split())


def _get_normal_appearance(annot: Dictionary) -> Optional[Stream]:
    """
    Gets a widget's normal appearance, when it is a stream.

    Args:
        annot (Dictionary): The widget annotation.

    Returns:
        Optional[Stream]: The normal appearance, or None when the widget has
            none or it is a dictionary of states.
    """
    appearance = annot.get(AP)
    normal = appearance.get(N) if isinstance(appearance, Dictionary) else None
    return normal if isinstance(normal, Stream) else None


def _get_drawn_text(normal: Stream, acroform: object) -> Optional[str]:
    """
    Reads the text an appearance shows in its variable text section.

    The section is marked `/Tx BMC ... EMC`. An appearance without one is
    read whole. The font is followed from the start of the stream, since
    a font set before the section is still in use in it, and `Q` restores
    the font `q` saved.

    Args:
        normal (Stream): The normal appearance.
        acroform (object): The AcroForm dictionary, for its fonts.

    Returns:
        Optional[str]: The text, empty for an appearance that shows none, or
            None when it can't be parsed, draws images, XObjects or shading
            there, has an operand of the wrong type for showing text in an
            array, or shows text without a font, in a font it doesn't know,
            as `_get_characters` and `_sets_font` describe, or in codes whose
            characters aren't known.
    """
    try:
        operations = list(parse_content_stream(normal))
    except (PikepdfError, ValueError):
        return None

    start, end = _find_section(operations)
    parts: list[str] = []
    characters: Optional[list[str]] = None
    saved: list[Optional[list[str]]] = []
    for index, instruction in enumerate(operations):
        operator, operands = str(instruction.operator), instruction.operands
        if operator == "q":
            saved.append(characters)
        elif operator == "Q" and saved:
            characters = saved.pop()
        elif operator == "Tf" and operands:
            font_name = operands[0]
            characters = (
                _get_characters(normal, acroform, font_name)
                if isinstance(font_name, Name)
                else None
            )
        elif operator == "gs" and operands and _sets_font(normal, operands[0]):
            characters = None
        elif not start < index < end:
            continue
        elif operator in _UNCLEAR_OPERATORS:
            return None
        elif operator in _SHOW_OPERATORS and operands:
            strings = operands[0] if operator == "TJ" else Array(operands[-1:])
            text = (
                _decode(characters, strings)
                if characters is not None and isinstance(strings, Array)
                else None
            )
            if text is None:
                return None
            parts.append(text)
    return " ".join(parts)


def _decode(characters: list[str], strings: Array) -> Optional[str]:
    """
    Reads the text that the strings of a text-showing operator show.

    Args:
        characters (list[str]): The character of each code of the font, as
            `_get_characters` gives them.
        strings (Array): The strings, and the numbers between them in a `TJ`
            array.

    Returns:
        Optional[str]: The text, or None when a code's character isn't known.
    """
    codes = b"".join(bytes(each) for each in strings if isinstance(each, String))
    shown = [characters[code] for code in codes]
    return None if "" in shown else "".join(shown)


def _find_section(operations: list) -> tuple[int, int]:
    """
    Finds the variable text section of a parsed appearance.

    Args:
        operations (list): The appearance's content stream operations.

    Returns:
        tuple[int, int]: The indexes of the section's `/Tx BMC` and of its
            `EMC`, or the number of operations when it has no end. An
            appearance without the section gives -1 and the number of
            operations, so all of it is read.
    """
    for start, (operands, operator) in enumerate(operations):
        if str(operator) == "BMC" and operands and operands[0] == Name.Tx:
            depth = 0
            for index in range(start, len(operations)):
                name = str(operations[index].operator)
                depth += name in ("BMC", "BDC")
                depth -= name == "EMC"
                if depth == 0:
                    return start, index
            return start, len(operations)
    return -1, len(operations)


def _sets_font(normal: Stream, name: object) -> bool:
    """
    Checks whether the graphics state that a `gs` operator sets has a font.

    Args:
        normal (Stream): The normal appearance, for its graphics states.
        name (object): The operator's operand, the graphics state's name.

    Returns:
        bool: True if the graphics state, found by its name in the
            appearance's resources, sets a font.
    """
    resources = normal.stream_dict.get(Resources)
    states = resources.get(ExtGState) if isinstance(resources, Dictionary) else None
    state = (
        states.get(name)
        if isinstance(states, Dictionary) and isinstance(name, Name)
        else None
    )
    return isinstance(state, Dictionary) and Font in state


def _get_characters(
    normal: Stream, acroform: object, font_name: Name
) -> Optional[list[str]]:
    """
    Gets the characters that the codes of an appearance's font show.

    The font is looked up in the appearance's resources, then in the
    AcroForm's default resources (`/DR`). `/WinAnsiEncoding` and
    `/MacRomanEncoding` give the characters, and a font whose encoding
    names neither uses its built-in encoding, as `_get_built_in_characters`
    describes. The glyphs its `/Differences` names change them, as
    `_apply_differences` describes.

    Args:
        normal (Stream): The normal appearance.
        acroform (object): The AcroForm dictionary.
        font_name (Name): The font's resource name, as `Tf` uses it.

    Returns:
        Optional[list[str]]: The character of each code from 0 to 255, empty
            for a code whose character isn't known, or None for a composite
            (`/Type0`) font or `/Differences` that isn't an array of codes
            and glyph names.
    """
    font = None
    for owner, key in ((normal.stream_dict, Resources), (acroform, DR)):
        resources = owner.get(key) if isinstance(owner, Dictionary) else None
        fonts = resources.get(Font) if isinstance(resources, Dictionary) else None
        font = fonts.get(font_name) if isinstance(fonts, Dictionary) else None
        if isinstance(font, Dictionary):
            break
    if not isinstance(font, Dictionary):
        return list(_get_built_in_characters(None))
    if font.get(Subtype) == "/Type0":
        return None
    encoding, differences = font.get(Encoding), None
    if isinstance(encoding, Dictionary):
        differences = encoding.get("/Differences")
        encoding = encoding.get("/BaseEncoding")
    characters = list(_ENCODINGS.get(str(encoding)) or _get_built_in_characters(font))
    if differences is None:
        return characters
    return _apply_differences(characters, differences)


def _get_built_in_characters(font: Optional[Dictionary]) -> tuple[str, ...]:
    """
    Gets the characters of a simple font's built-in encoding.

    A standard Type 1 font, such as Helvetica, uses the standard encoding.
    PDF viewers read the codes of other fonts in different encodings, which
    agree only on the printable ASCII characters, so other codes aren't
    known. The codes of a symbolic font, such as Symbol or one whose
    descriptor's flags say so, aren't known.

    Args:
        font (Optional[Dictionary]): The font, or None when it isn't found.

    Returns:
        tuple[str, ...]: The character of each code from 0 to 255, empty for
            a code whose character isn't known.
    """
    if font is None:
        return _PRINTABLE_ASCII
    descriptor = font.get(FontDescriptor)
    flags = descriptor.get(Flags) if isinstance(descriptor, Dictionary) else None
    base_font = str(font.get(BaseFont))
    if base_font in _SYMBOLIC_FONTS or (
        isinstance(flags, int) and flags & _SYMBOLIC_FLAG
    ):
        return _NO_CHARACTERS
    if font.get(Subtype) == "/Type1" and base_font in _STANDARD_FONTS:
        return _STANDARD_ENCODING
    return _PRINTABLE_ASCII


def _apply_differences(
    characters: list[str], differences: object
) -> Optional[list[str]]:
    """
    Gives the codes that an encoding's `/Differences` lists their glyphs' characters.

    Each code is followed by the names of the glyphs of it and the codes
    after it. fontTools reads a name as Adobe's glyph list does, and a name
    it doesn't know, such as `.notdef`, gives a code whose character isn't
    known.

    Args:
        characters (list[str]): The character of each code from 0 to 255,
            changed in place.
        differences (object): The encoding's `/Differences`.

    Returns:
        Optional[list[str]]: The characters, or None when `/Differences`
            isn't an array of codes and glyph names, or names a glyph for a
            code past 255.
    """
    if not isinstance(differences, Array):
        return None
    code = 0
    for item in differences:
        if isinstance(item, int):
            code = int(item)
        elif isinstance(item, Name) and 0 <= code < len(characters):
            characters[code] = toUnicode(str(item)[1:])
            code += 1
        else:
            return None
    return characters
