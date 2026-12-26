"""Read the fonts and other resources an appearance names, and the text their codes show."""

from typing import TypeAlias

from pikepdf import (
    Array,
    ContentStreamInlineImage,
    ContentStreamInstruction,
    Dictionary,
    Name,
    Stream,
    String,
)

from ...backends.fonttools import glyph_character, standard_encoding
from ...backends.reportlab.fonts import STANDARD_FONTS
from ...core.constants import ENCODING_CODECS
from ...core.pdf_names import (
    DR,
    BaseFont,
    Encoding,
    ExtGState,
    Flags,
    Font,
    FontDescriptor,
    Resources,
    Subtype,
)
from ..unicode_font import generated_characters

CharacterMap: TypeAlias = list[str] | dict[int, str]
_Instruction: TypeAlias = ContentStreamInstruction | ContentStreamInlineImage

# the character of each code from 0 to 255 in the simple font encodings a
# drawing's text is read in, empty for a code whose character isn't known
_ENCODINGS = {
    name: tuple(bytes(range(256)).decode(codec, "replace"))
    for name, codec in ENCODING_CODECS.items()
}
_PRINTABLE_ASCII = tuple(chr(code) if 32 <= code < 127 else "" for code in range(256))
_NO_CHARACTERS = ("",) * 256
_SYMBOLIC_FONTS = {"/Symbol", "/ZapfDingbats"}
# the standard Type 1 fonts whose built-in encoding is the standard encoding
_STANDARD_FONTS = {f"/{name}" for name in STANDARD_FONTS} - _SYMBOLIC_FONTS
_SYMBOLIC_FLAG = 4


def follow_font(
    normal: Stream,
    acroform: object,
    instruction: _Instruction,
    characters: CharacterMap | None,
    saved: list[CharacterMap | None],
) -> CharacterMap | None:
    """
    Follows the font in use through a `q`, `Q`, `Tf` or `gs` operation.

    `q` saves the font's characters in `saved` and `Q` restores the last
    ones saved. A `Tf` with a name selects that font, and one without a name,
    or a `gs` that sets a font, as `_sets_font` describes, leaves no known
    font. Other operations leave the font as it is.

    Args:
        normal (Stream): The stream a widget shows.
        acroform (object): The AcroForm dictionary, for its fonts.
        instruction (_Instruction): The operation.
        characters (CharacterMap | None): The characters of the font in use.
        saved (list[CharacterMap | None]): The characters `q` saved, changed
            in place.

    Returns:
        CharacterMap | None: The characters of the font in use after the
            operation, or None without a known font.
    """
    operator, operands = str(instruction.operator), instruction.operands
    if operator == "q":
        saved.append(characters)
    elif operator == "Q" and saved:
        return saved.pop()
    elif operator == "Tf" and operands:
        return _get_font_characters(normal, acroform, operands[0])
    elif operator == "gs" and operands and _sets_font(normal, operands[0]):
        return None
    return characters


def _get_font_characters(
    normal: Stream, acroform: object, font_name: object
) -> CharacterMap | None:
    """
    Gets the characters of the font a `Tf` selects.

    Args:
        normal (Stream): The stream a widget shows.
        acroform (object): The AcroForm dictionary, for its fonts.
        font_name (object): The `Tf`'s first operand.

    Returns:
        CharacterMap | None: The characters, as `get_characters` or
            `generated_characters` reads them, or None when the operand isn't
            a name or the font isn't known.
    """
    if not isinstance(font_name, Name):
        return None
    font = find_font(normal, acroform, font_name)
    return get_characters(font) or generated_characters(font)


def decode_operands(
    characters: CharacterMap | None, instruction: _Instruction
) -> str | None:
    """
    Reads the text that a text-showing operation shows.

    Args:
        characters (CharacterMap | None): The characters of the font in use.
        instruction (_Instruction): The operation, such as a `Tj` or `TJ`,
            whose operands aren't empty.

    Returns:
        str | None: The text, or None without a known font, when the
            operand isn't an array of strings for `TJ`, or when a code's
            character isn't known.
    """
    operands = instruction.operands
    strings = operands[0] if str(instruction.operator) == "TJ" else Array(operands[-1:])
    if characters is None or not isinstance(strings, Array):
        return None
    return _decode(characters, strings)


def _decode(characters: CharacterMap, strings: Array) -> str | None:
    """
    Reads the text that the strings of a text-showing operator show.

    Args:
        characters: Single-byte codes from `get_characters` or two-byte
            codes from `generated_characters`.
        strings (Array): The strings, and the numbers between them in a `TJ`
            array.

    Returns:
        str | None: The text, or None when a code's character isn't known.
    """
    codes = b"".join(bytes(each) for each in strings if isinstance(each, String))
    if isinstance(characters, dict):
        if len(codes) % 2:
            return None
        shown = [
            characters.get(int.from_bytes(codes[i : i + 2], "big"), "")
            for i in range(0, len(codes), 2)
        ]
    else:
        shown = [characters[code] for code in codes]
    return None if "" in shown else "".join(shown)


def _sets_font(normal: Stream, name: object) -> bool:
    """
    Checks whether the graphics state that a `gs` operator sets has a font.

    Args:
        normal (Stream): The stream a widget shows, for its graphics states.
        name (object): The operator's operand, the graphics state's name.

    Returns:
        bool: True if the graphics state, found by its name in the
            appearance's resources, sets a font.
    """
    state = (
        find_resource(normal, None, ExtGState, name, (Dictionary,))
        if isinstance(name, Name)
        else None
    )
    return isinstance(state, Dictionary) and Font in state


def find_font(
    normal: Stream | None, acroform: object, font_name: Name
) -> Dictionary | None:
    """
    Finds the font that an appearance names, as `find_resource` finds it.

    Args:
        normal (Stream | None): The stream the widget shows, or None for
            a widget that shows none.
        acroform (object): The AcroForm dictionary.
        font_name (Name): The font's resource name, as `Tf` uses it.

    Returns:
        Dictionary | None: The font, or None when it isn't found.
    """
    font = find_resource(normal, acroform, Font, font_name, (Dictionary,))
    return font if isinstance(font, Dictionary) else None


def find_resource(
    normal: Stream | None,
    acroform: object,
    category: str,
    name: Name,
    kinds: tuple[type, ...],
) -> object | None:
    """
    Finds a resource that an appearance names.

    The resource is looked up in the appearance's resources, then in the
    AcroForm's default resources (`/DR`).

    Args:
        normal (Stream | None): The stream the widget shows, or None for
            a widget that shows none.
        acroform (object): The AcroForm dictionary.
        category (str): The kind of resource, such as `/Font`.
        name (Name): The resource's name, as the operations use it.
        kinds (tuple[type, ...]): The types the resource can have.

    Returns:
        object | None: The first resource of one of the types, or None
            when there is none.
    """
    stream_dict = normal.stream_dict if normal is not None else None
    for owner, key in ((stream_dict, Resources), (acroform, DR)):
        resources = owner.get(key) if isinstance(owner, Dictionary) else None
        entries = resources.get(category) if isinstance(resources, Dictionary) else None
        value = entries.get(name) if isinstance(entries, Dictionary) else None
        if isinstance(value, kinds):
            return value
    return None


def get_characters(font: Dictionary | None) -> list[str] | None:
    """
    Gets the characters that the codes of a font show.

    Only the printable ASCII characters of a font that isn't found are known.
    `/WinAnsiEncoding` and `/MacRomanEncoding` give the characters, and a
    font whose encoding names neither uses its built-in encoding, as
    `_get_built_in_characters` describes. The glyphs its `/Differences`
    names change them, as `_apply_differences` describes.

    Args:
        font (Dictionary | None): The font, as `find_font` finds it.

    Returns:
        list[str] | None: The character of each code from 0 to 255, empty
            for a code whose character isn't known, or None for a composite
            (`/Type0`) font or `/Differences` that isn't an array of codes
            and glyph names.
    """
    if font is None:
        return list(_PRINTABLE_ASCII)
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


def _get_built_in_characters(font: Dictionary) -> tuple[str, ...]:
    """
    Gets the characters of a simple font's built-in encoding.

    A standard Type 1 font, such as Helvetica, uses the standard encoding.
    PDF viewers read the codes of other fonts in different encodings, which
    agree only on the printable ASCII characters, so other codes aren't
    known. The codes of a symbolic font, such as Symbol or one whose
    descriptor's flags say so, aren't known.

    Args:
        font (Dictionary): The font.

    Returns:
        tuple[str, ...]: The character of each code from 0 to 255, empty for
            a code whose character isn't known.
    """
    descriptor = font.get(FontDescriptor)
    flags = descriptor.get(Flags) if isinstance(descriptor, Dictionary) else None
    base_font = str(font.get(BaseFont))
    if base_font in _SYMBOLIC_FONTS or (
        isinstance(flags, int) and flags & _SYMBOLIC_FLAG
    ):
        return _NO_CHARACTERS
    if font.get(Subtype) == "/Type1" and base_font in _STANDARD_FONTS:
        return standard_encoding()
    return _PRINTABLE_ASCII


def _apply_differences(characters: list[str], differences: object) -> list[str] | None:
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
        list[str] | None: The characters, or None when `/Differences`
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
            characters[code] = glyph_character(str(item)[1:])
            code += 1
        else:
            return None
    return characters
