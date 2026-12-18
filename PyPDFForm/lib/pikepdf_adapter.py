# -*- coding: utf-8 -*-
"""Own qpdf documents, their serialization and appearance generation."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from io import BytesIO
from typing import Optional
from warnings import catch_warnings, filterwarnings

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

from .constants import AP, DR, Ch, Encoding, Font, N, Resources, Tx, V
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

# the Python codecs of the simple font encodings a drawing's text is read in
_TEXT_CODECS = {"/WinAnsiEncoding": "cp1252", "/MacRomanEncoding": "mac_roman"}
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
    are. A dropdown is drawn with the text it shows, instead of its value.
    `/NeedAppearances` is removed, as qpdf removes it after drawing.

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
                _draw(field, Annotation(annot), text)
                drawn.add(position)
        if isinstance(acroform, Dictionary) and "/NeedAppearances" in acroform:
            del acroform["/NeedAppearances"]
        return save_pdf(pdf), frozenset(drawn)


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
    appearance = annot.get(AP)
    normal = appearance.get(N) if isinstance(appearance, Dictionary) else None
    if not isinstance(normal, Stream):
        return text != ""
    drawn = _get_drawn_text(normal, acroform)
    if text is None or drawn is None:
        return False
    return "".join(text.split()) != "".join(drawn.split())


def _get_drawn_text(normal: Stream, acroform: object) -> Optional[str]:
    """
    Reads the text an appearance shows in its variable text section.

    The section is marked `/Tx BMC ... EMC`. An appearance without one is
    read whole.

    Args:
        normal (Stream): The normal appearance.
        acroform (object): The AcroForm dictionary, for its fonts.

    Returns:
        Optional[str]: The text, empty for an appearance that shows none, or
            None when it can't be parsed, draws images, XObjects or shading
            there, has an operand of the wrong type for setting a font or
            showing text in an array, or shows text in a font whose codes
            aren't characters.
    """
    try:
        operations = list(parse_content_stream(normal))
    except (PikepdfError, ValueError):
        return None

    section = operations
    for start, (operands, operator) in enumerate(operations):
        if str(operator) == "BMC" and operands and operands[0] == Name.Tx:
            depth, end = 0, len(operations)
            for index in range(start, len(operations)):
                name = str(operations[index].operator)
                depth += name in ("BMC", "BDC")
                depth -= name == "EMC"
                if depth == 0:
                    end = index
                    break
            section = operations[start + 1 : end]
            break

    parts, codec = [], "cp1252"
    for instruction in section:
        operator = str(instruction.operator)
        if operator in _UNCLEAR_OPERATORS:
            return None
        operands = instruction.operands
        if operator == "Tf" and operands:
            font_name = operands[0]
            codec = (
                _get_codec(normal, acroform, font_name)
                if isinstance(font_name, Name)
                else None
            )
            if codec is None:
                return None
        elif operator in _SHOW_OPERATORS and operands:
            strings = operands[0] if operator == "TJ" else Array(operands[-1:])
            if not isinstance(strings, Array):
                return None
            parts.append(
                "".join(
                    bytes(each).decode(codec, "replace")
                    for each in strings
                    if isinstance(each, String)
                )
            )
    return " ".join(parts)


def _get_codec(normal: Stream, acroform: object, font_name: Name) -> Optional[str]:
    """
    Gets the Python codec to read the codes of an appearance's font as characters.

    The font is looked up in the appearance's resources, then in the
    AcroForm's default resources (`/DR`).

    Args:
        normal (Stream): The normal appearance.
        acroform (object): The AcroForm dictionary.
        font_name (Name): The font's resource name, as `Tf` uses it.

    Returns:
        Optional[str]: `mac_roman` for `/MacRomanEncoding`, `cp1252` for
            other simple fonts and fonts that aren't found, and None for a
            composite (`/Type0`) font.
    """
    for owner, key in ((normal.stream_dict, Resources), (acroform, DR)):
        resources = owner.get(key) if isinstance(owner, Dictionary) else None
        fonts = resources.get(Font) if isinstance(resources, Dictionary) else None
        font = fonts.get(font_name) if isinstance(fonts, Dictionary) else None
        if isinstance(font, Dictionary):
            if font.get("/Subtype") == "/Type0":
                return None
            encoding = font.get(Encoding)
            if isinstance(encoding, Dictionary):
                encoding = encoding.get("/BaseEncoding")
            return _TEXT_CODECS.get(str(encoding), "cp1252")
    return "cp1252"
