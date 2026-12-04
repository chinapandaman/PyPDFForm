# -*- coding: utf-8 -*-
"""
Keeps the fonts of the fields of PDFs that are merged.

The default appearance (`/DA`) of a field names its font, such as `/F1`, which
is a font resource of the AcroForm (`/DR`). `merge_pdfs` keeps the font
resources of every PDF, and `FontNames` first renames the ones whose name is
another font in an earlier PDF, so each field keeps its font.
"""

from contextlib import suppress
from re import fullmatch
from typing import Dict, List, NamedTuple, Optional, Tuple

from pypdf import PdfWriter
from pypdf.generic import (
    ByteStringObject,
    DictionaryObject,
    NameObject,
    TextStringObject,
)

from .constants import DA, DR, FONT_NAME_PREFIX, AcroForm, Annots, Font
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


class FontNames:
    """
    The names of the fonts of PDFs that are merged, each the name of one font.

    Attributes:
        digests (Dict[str, Optional[bytes]]): The font that each name is in the
            PDFs so far, as the digest of its content, or None for a name such
            as `/F1` that fields use but is no font of their PDF.
    """

    def __init__(self) -> None:
        """
        Initializes the names, of no PDF yet.
        """
        super().__init__()
        self.digests: Dict[str, Optional[bytes]] = {}

    def keep(self, writer: PdfWriter) -> KeptFonts:
        """
        Changes a PDF so that its fields keep their fonts in the merged PDF.

        A font whose name is another font in an earlier PDF is renamed to the
        name that an earlier PDF has for it, or else to the next unused name
        such as `/F2`. A name that is a font of the PDF isn't used, since the
        appearances of its fields can have the fonts of the PDF too. The
        default appearances that name a renamed font are changed, except ones
        that can't be read.

        A name such as `/F1` that is no font of its PDF is also renamed, so it
        doesn't become a font of another PDF. Other such names, such as
        `/Helv`, say which font they are, so they aren't renamed.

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
        fonts = get_form_fonts(writer)
        digests: Dict[str, Optional[bytes]] = {
            name: get_content_digest(font) for name, font in fonts.items()
        }
        for _, name in used:
            if fullmatch(rf"{FONT_NAME_PREFIX}[0-9]+", name):
                digests.setdefault(name, None)

        renamed = {}
        for name, digest in digests.items():
            if self.digests.get(name, digest) != digest:
                known = (
                    each
                    for each, other in self.digests.items()
                    if other == digest and each not in digests
                )
                new_name = next(known, None) or get_new_font_name(
                    [*self.digests, *digests]
                )
                renamed[name] = new_name
                self.digests[new_name] = digest
        self.digests.update(
            {name: digest for name, digest in digests.items() if name not in renamed}
        )

        if renamed:
            _rename(writer, used, renamed)
        return KeptFonts(renamed, changed or bool(renamed))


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


def _get_used_fonts(writer: PdfWriter) -> List[Tuple[DictionaryObject, str]]:
    """
    Gets the names of the fonts that fields and annotations use.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        List[Tuple[DictionaryObject, str]]: Each field, widget, or other
            annotation whose own `/DA` sets a font, such as a text annotation,
            and the font's name, as `get_form_fonts` gives it.
    """
    objects = get_fields(writer)
    for page in writer.pages:
        objects.extend(each.get_object() for each in get_array(page, Annots))

    result: Dict[int, Tuple[DictionaryObject, str]] = {}
    for obj in objects:
        if isinstance(obj, DictionaryObject) and id(obj) not in result:
            font = read_default_appearance(get_entry(obj, DA)).font
            if font is not None:
                # viewers also read a font written without a slash
                name = f"/{font.removeprefix('/')}".encode("utf-8", "replace")
                result[id(obj)] = (
                    obj,
                    NameObject.unnumber(name).decode("utf-8", "replace"),
                )

    return list(result.values())


def _rename(
    writer: PdfWriter,
    used: List[Tuple[DictionaryObject, str]],
    renamed: Dict[str, str],
) -> None:
    """
    Renames fonts of a PDF.

    The AcroForm gets new dictionaries of its fonts, since pages can share
    the ones it has.

    Args:
        writer (PdfWriter): The PDF.
        used (List[Tuple[DictionaryObject, str]]): The fonts that fields and
            annotations use, as `_get_used_fonts` gives them.
        renamed (Dict[str, str]): The new name of each font to rename.
    """
    for obj, name in used:
        if name in renamed:
            # a /DA with a font operator that can't be read, left as it is
            with suppress(ValueError):
                result = change_font(get_entry(obj, DA), renamed[name])
                obj[NameObject(DA)] = (
                    ByteStringObject(result)
                    if isinstance(result, bytes)
                    else TextStringObject(result)
                )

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
