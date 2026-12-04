# -*- coding: utf-8 -*-
"""
Keeps the fonts of the fields of PDFs that are merged.

The default appearance (`/DA`) of a field names its font, such as `/F1`, which
is a font resource of the AcroForm (`/DR`). `merge_pdfs` keeps the font
resources of every PDF, and `FontNames` first renames the ones whose name is
another font in an earlier PDF, so each field keeps its font.
"""

from contextlib import suppress
from io import BytesIO
from typing import Dict, List, NamedTuple, Optional

from pypdf import PdfWriter
from pypdf.generic import (
    ByteStringObject,
    DictionaryObject,
    NameObject,
    TextStringObject,
    encode_pdfdocencoding,
)

from .constants import (
    DA,
    DEFAULT_FONT,
    DR,
    HELVETICA_NAME,
    MISSING_FONT_PREFIX,
    AcroForm,
    Annots,
    BaseFont,
    Font,
    FontDescriptor,
)
from .default_appearance import change_font, read_default_appearance
from .field_tree import get_fields, get_page_widgets
from .font import get_new_font_name
from .patterns import resolve_inherited_entry
from .utils import (
    get_array,
    get_content_digest,
    get_dictionary,
    get_entry,
    get_form_fonts,
)


class KeptFonts(NamedTuple):
    """
    What `FontNames.keep` did to a PDF.

    Attributes:
        renamed (Dict[str, str]): The new name of each font it renamed, by its
            name before.
        changed (bool): Whether it changed the PDF.
    """

    renamed: Dict[str, str]
    changed: bool


class _UsedFont(NamedTuple):
    """
    A font that a default appearance sets.

    Attributes:
        owner (DictionaryObject): The field or annotation with the `/DA`.
        text (str): The font's name as the `/DA` writes it, such as
            `/My#20Font`.
        name (str): The name as `get_form_fonts` gives it, such as `/My Font`.
    """

    owner: DictionaryObject
    text: str
    name: str


class _NamedFont(NamedTuple):
    """
    The font that a name is in a PDF.

    Attributes:
        digest (Optional[bytes]): The digest of the font's content, or None for
            a name that fields use but is no font of their PDF.
        helvetica (bool): Whether the font is the standard Helvetica, which
            isn't embedded.
    """

    digest: Optional[bytes]
    helvetica: bool


_MISSING = _NamedFont(None, False)


class FontNames:
    """
    The names of the fonts of PDFs that are merged, each the name of one font.

    Attributes:
        fonts (Dict[str, _NamedFont]): The font that each name is in the PDFs
            so far.
    """

    def __init__(self) -> None:
        """
        Initializes the names, of no PDF yet.
        """
        super().__init__()
        self.fonts: Dict[str, _NamedFont] = {}

    def keep(self, writer: PdfWriter) -> KeptFonts:
        """
        Changes a PDF so that its fields keep their fonts in the merged PDF.

        A font whose name is another font in an earlier PDF is renamed, as
        `_give` describes, and so are the default appearances that name it,
        except ones that can't be read. They also change when they write the
        name in another way than the merged PDF does, since pypdf writes every
        name in UTF-8.

        A name that is no font of its PDF, such as a missing `/Arial`, is drawn
        in a font that the viewer chooses, so it is no font in the merged PDF
        either. The exception is `/Helv`, which can become the standard
        Helvetica of another PDF. That is the font it stands for, and created
        fields use it in a PDF without fonts.

        Fields that use the AcroForm's `/DA` get it as their own, since the
        merged PDF has none.

        Args:
            writer (PdfWriter): The PDF.

        Returns:
            KeptFonts: The fonts that were renamed, and whether the PDF
                changed.
        """
        changed = _write_document_defaults(writer)
        used = _get_used_fonts(writer)
        fonts = {
            name: _NamedFont(get_content_digest(font), _is_helvetica(font.get_object()))
            for name, font in get_form_fonts(writer).items()
        }
        for each in used:
            fonts.setdefault(each.name, _MISSING)

        renamed = {}
        for name, font in fonts.items():
            if self._collides(name, font):
                renamed[name] = self._give(font, fonts)
                self.fonts[renamed[name]] = font
        for name, font in fonts.items():
            if name not in renamed and self.fonts.get(name, _MISSING) == _MISSING:
                self.fonts[name] = font

        for each in used:
            if each.name in renamed or fonts[each.name] != _MISSING:
                changed |= _write_name(each, renamed.get(each.name, each.name))
        if renamed:
            _rename_resources(writer, renamed)
        return KeptFonts(renamed, changed or bool(renamed))

    def _collides(self, name: str, font: _NamedFont) -> bool:
        """
        Checks whether a name is another font in an earlier PDF.

        Args:
            name (str): The name.
            font (_NamedFont): The font that it is in this PDF.

        Returns:
            bool: True if it is another font.
        """
        earlier = self.fonts.get(name, font)
        if name == HELVETICA_NAME and _MISSING in (earlier, font):
            return not (earlier.helvetica or font.helvetica or earlier == font)
        return earlier != font

    def _give(self, font: _NamedFont, own: Dict[str, _NamedFont]) -> str:
        """
        Gives a font a name that is no other font.

        It is the name that an earlier PDF has for the font, or else the next
        unused name such as `/F2`. A name of this PDF isn't used, since the
        appearances of its fields can have the fonts of the PDF too. A missing
        font gets a name that fonts registered later don't get.

        Args:
            font (_NamedFont): The font.
            own (Dict[str, _NamedFont]): The fonts of its PDF, by name.

        Returns:
            str: The name.
        """
        names = {*self.fonts, *own}
        if font == _MISSING:
            number = 1
            while f"{MISSING_FONT_PREFIX}{number}" in names:
                number += 1
            return f"{MISSING_FONT_PREFIX}{number}"

        # a default appearance can't have a NUL in a name
        known = (
            name
            for name, other in self.fonts.items()
            if other == font and name not in own and "\x00" not in name
        )
        return next(known, None) or get_new_font_name(names)


def _is_helvetica(font: object) -> bool:
    """
    Checks whether a font is the standard Helvetica, which isn't embedded.

    Args:
        font (object): The font dictionary.

    Returns:
        bool: True if it is.
    """
    return (
        isinstance(font, DictionaryObject)
        and get_entry(font, BaseFont) == f"/{DEFAULT_FONT}"
        and get_entry(font, FontDescriptor) is None
    )


def _write_document_defaults(writer: PdfWriter) -> bool:
    """
    Writes the AcroForm's `/DA` to the fields that use it.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        bool: Whether a field uses it.
    """
    acroform = get_dictionary(writer.root_object, AcroForm)
    default = get_entry(acroform, DA) if acroform is not None else None
    result = False
    if isinstance(default, (TextStringObject, ByteStringObject)):
        for widget in get_page_widgets(writer.pages):
            # a /Parent cycle, which has no /DA
            with suppress(ValueError):
                entry = resolve_inherited_entry(widget, DA, None)
                if entry.value is None:
                    entry.target[NameObject(DA)] = default
                    result = True

    return result


def _get_used_fonts(writer: PdfWriter) -> List[_UsedFont]:
    """
    Gets the fonts that fields and annotations use.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        List[_UsedFont]: The font of each field, widget, or other annotation
            whose own `/DA` sets one, such as a text annotation. A font written
            without a slash isn't a name, so it is left out.
    """
    objects = get_fields(writer)
    for page in writer.pages:
        objects.extend(each.get_object() for each in get_array(page, Annots))

    result: Dict[int, _UsedFont] = {}
    for obj in objects:
        if isinstance(obj, DictionaryObject) and id(obj) not in result:
            default_appearance = get_entry(obj, DA)
            text = read_default_appearance(default_appearance).font
            if text is not None and text.startswith("/"):
                # decoded as pypdf decodes the names of the font resources
                name = NameObject.read_from_stream(
                    BytesIO(_encode(text, default_appearance)), writer
                )
                result[id(obj)] = _UsedFont(obj, text, name)

    return list(result.values())


def _encode(text: str, default_appearance: object) -> bytes:
    """
    Gets the bytes of a part of a default appearance.

    Args:
        text (str): The part, as `read_default_appearance` reads it.
        default_appearance (object): The `/DA` value.

    Returns:
        bytes: The bytes, which are in UTF-8 for a `/DA` that pypdf reads as
            text in another encoding than PDFDocEncoding.
    """
    if isinstance(default_appearance, bytes):
        return text.encode("latin-1")
    try:
        return encode_pdfdocencoding(text)
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace")


def _write_name(used: _UsedFont, name: str) -> bool:
    """
    Writes a font's name into the default appearance that sets the font.

    Args:
        used (_UsedFont): The font.
        name (str): The name, such as `/My Font`.

    Returns:
        bool: Whether the default appearance changed. One with a font operator
            that can't be read doesn't.
    """
    # written as pypdf writes names, such as with #20 for a space
    text = NameObject(name).renumber().decode()
    if text == used.text:
        return False

    try:
        result = change_font(get_entry(used.owner, DA), text)
    except ValueError:
        return False
    used.owner[NameObject(DA)] = (
        ByteStringObject(result)
        if isinstance(result, bytes)
        else TextStringObject(result)
    )
    return True


def _rename_resources(writer: PdfWriter, renamed: Dict[str, str]) -> None:
    """
    Renames font resources of a PDF's AcroForm.

    The AcroForm gets new dictionaries of its fonts, since pages can share
    the ones it has.

    Args:
        writer (PdfWriter): The PDF.
        renamed (Dict[str, str]): The new name of each font to rename.
    """
    fonts = get_form_fonts(writer)
    acroform = get_dictionary(writer.root_object, AcroForm)
    if fonts and acroform is not None:
        acroform[NameObject(DR)] = DictionaryObject(
            {
                NameObject(Font): DictionaryObject(
                    {
                        NameObject(renamed.get(name, name)): font
                        for name, font in fonts.items()
                    }
                )
            }
        )
