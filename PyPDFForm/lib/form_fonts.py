# -*- coding: utf-8 -*-
"""
Keeps the fonts of the fields of PDFs that are merged, split into pages, or
given a new font.

The default appearance (`/DA`) of a field names its font, such as `/F1`, which
is a font resource of the AcroForm (`/DR`). Merging and extracting pages write
a new AcroForm, so the font resources are copied to it. Fields that use the
AcroForm's own `/DA` get it as theirs, since the new AcroForm has none.

A field can name a font that the AcroForm doesn't have. A viewer then draws
the field in a fallback font. A registered font gets a name that no field
uses, as `get_font_names_in_use` finds them, so the field keeps its fallback
font.

`merge_pdfs` keeps the font resources of every PDF, and `FontNames` first
renames the ones whose name is another font in an earlier PDF. A name that is
no font of its PDF doesn't become a font of another PDF either.

`get_page_streams` keeps the font resources that the fields of each page use,
and the registered ones, as `PageFonts` chooses them.

Viewers compare names by their bytes, and pypdf changes the bytes of names that
aren't UTF-8, so `rename_undecodable_fonts` renames those fonts before that.

A `/DA` can end with extra operands, such as the `0 0` in `/F1 12 Tf 0 g 0 0`.
Viewers such as Poppler skip them and still use the font. So merging and
registering a font read the font of such a `/DA` too, and merging renames it
when needed, keeping the extra operands.
"""

from collections.abc import Iterable
from contextlib import suppress
from io import BytesIO
from re import fullmatch
from typing import Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

from pikepdf import Dictionary, Pdf, String
from pypdf import PdfReader, PdfWriter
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
    FONT_NAME_PREFIX,
    FT,
    HELVETICA_NAME,
    MISSING_FONT_PREFIX,
    PUSHBUTTON,
    AcroForm,
    Annots,
    BaseFont,
    Btn,
    Font,
    FontDescriptor,
    Sig,
)
from .default_appearance import change_font, read_default_appearance
from .field_tree import get_fields, get_page_widgets, is_widget_annotation
from .patterns import check_field_flag, resolve_inherited_entry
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
        except ones that can't be read. A default appearance with extra
        operands at the end, such as `/F1 12 Tf 0 g 0 0`, is renamed too.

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
        changed = _write_document_default(_get_document_default(writer), writer)
        used = _get_used_fonts(writer)
        fonts = {
            name: _NamedFont(get_content_digest(font), _is_helvetica(font.get_object()))
            for name, font in get_form_fonts(writer).items()
        }
        for _, name in used:
            fonts.setdefault(name, _MISSING)

        renamed = {}
        for name, font in fonts.items():
            if self._collides(name, font):
                renamed[name] = self._give(font, fonts)
                self.fonts[renamed[name]] = font
        for name, font in fonts.items():
            if name not in renamed and self.fonts.get(name, _MISSING) == _MISSING:
                self.fonts[name] = font

        if renamed:
            _rename(writer, used, renamed)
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
        earlier = self.fonts.get(name)
        if earlier is None or earlier == font:
            return False

        # a missing /Helv can be the standard Helvetica
        one_missing = _MISSING in (earlier, font)
        one_helvetica = earlier.helvetica or font.helvetica
        return not (name == HELVETICA_NAME and one_missing and one_helvetica)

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


class PageFonts:
    """
    The fonts that pages extracted from a PDF keep.

    Attributes:
        registered (FrozenSet[str]): The names of the registered fonts, which
            every page keeps.
    """

    def __init__(self, registered: FrozenSet[str]) -> None:
        """
        Initializes the fonts.

        Args:
            registered (FrozenSet[str]): The names of the registered fonts.
        """
        super().__init__()
        self.registered = registered

    def rename(self, stream: bytes, reader: PdfReader) -> bytes:
        """
        Renames the fonts of a PDF whose names aren't UTF-8.

        Args:
            stream (bytes): The PDF that pages are extracted from.
            reader (PdfReader): The PDF, as pypdf reads it.

        Returns:
            bytes: The PDF, as `rename_undecodable_fonts` describes.
        """
        return rename_undecodable_fonts(stream, reader)

    def keep(self, reader: PdfReader, writer: PdfWriter) -> Set[str]:
        """
        Chooses the fonts of a page, whose fields then keep their fonts.

        Fields that show text and use the AcroForm's `/DA` get it as their own,
        since the page has none. The font of each such widget is the one that
        its `/DA` sets, or else the nearest field's above it, so a font that
        only overridden fields set isn't kept. Fields that don't show text,
        such as checkboxes, use no font, even with a `/DA` of their own.

        Args:
            reader (PdfReader): The PDF that the page is extracted from.
            writer (PdfWriter): The PDF of the page, with its annotations.

        Returns:
            Set[str]: The names of the registered fonts and the fonts that the
                page's fields and annotations use.
        """
        default = _get_document_default(reader)
        _write_document_default(default, writer, text_only=True)
        names = set(self.registered)
        for page in writer.pages:
            for each in get_array(page, Annots):
                name = _get_effective_font(each.get_object())
                if name is not None:
                    names.add(name)

        return names


def _get_effective_font(annot: DictionaryObject) -> Optional[str]:
    """
    Gets the name of the font that a widget or other annotation uses.

    A widget of a field that doesn't show text, such as a checkbox, uses none.

    Args:
        annot (DictionaryObject): The annotation, such as a text annotation.

    Returns:
        Optional[str]: The name, or None when it uses no font, such as when its
            `/Parent` chain has a cycle before a `/DA` is found.
    """
    if not is_widget_annotation(annot):
        return _read_font_name(get_entry(annot, DA))
    if not _shows_text(annot):
        return None
    try:
        return _read_font_name(resolve_inherited_entry(annot, DA, None).value)
    except ValueError:
        return None


def _shows_text(widget: DictionaryObject) -> bool:
    """
    Checks whether a widget can show text in a font.

    Checkboxes, radio buttons, and signatures can't. They are found by their
    field type (`/FT`) and the pushbutton flag, rather than by how filling
    tells them apart, which needs more, such as an appearance state.

    Args:
        widget (DictionaryObject): The widget annotation.

    Returns:
        bool: False for a checkbox, radio button, or signature, and True for
            any other widget, such as one whose type or flags can't be read.
    """
    try:
        field_type = resolve_inherited_entry(widget, FT, None).value
        if field_type == Btn:
            return check_field_flag(widget, PUSHBUTTON)
    except ValueError:
        return True

    return field_type != Sig


def _get_document_default(pdf: PdfReader | PdfWriter) -> object:
    """
    Gets the AcroForm's `/DA`, the default appearance of the document.

    Args:
        pdf (PdfReader | PdfWriter): The PDF.

    Returns:
        object: The `/DA` value, or None when the PDF has none.
    """
    acroform = get_dictionary(pdf.root_object, AcroForm)
    return get_entry(acroform, DA) if acroform is not None else None


def _write_document_default(
    default: object, writer: PdfWriter, text_only: bool = False
) -> bool:
    """
    Writes the document's default appearance to the fields that use it.

    Args:
        default (object): The AcroForm's `/DA` value, as
            `_get_document_default` gets it. One that isn't a string is left
            out.
        writer (PdfWriter): The PDF with the fields.
        text_only (bool): Whether to leave out fields that don't show text, such
            as checkboxes. Defaults to False.

    Returns:
        bool: Whether a field got it.
    """
    result = False
    if isinstance(default, (TextStringObject, ByteStringObject)):
        for widget in get_page_widgets(writer.pages):
            if text_only and not _shows_text(widget):
                continue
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

    A `/DA` with extra operands at the end, such as `/F1 12 Tf 0 g 0 0`,
    counts too, since viewers such as Poppler skip the extra operands and
    still use its font.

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
            name = _read_font_name(get_entry(obj, DA), ignore_trailing_operands=True)
            if name is not None:
                result[id(obj)] = (obj, name)

    return list(result.values())


def get_font_names_in_use(writer: PdfWriter) -> Set[str]:
    """
    Gets the names of the fonts that fields and annotations use.

    This includes the font of the AcroForm's own `/DA`, which fields without a
    `/DA` of their own use. A name can be missing from the AcroForm's fonts.
    A `/DA` that ends with operands that no operator uses, such as
    `/F1 12 Tf 0 g 0 0`, counts too, since viewers such as Poppler still use
    its font.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        Set[str]: The names, such as `/F1`, as `get_form_fonts` gives them.
    """
    result = {name for _, name in _get_used_fonts(writer)}
    default = _read_font_name(
        _get_document_default(writer), ignore_trailing_operands=True
    )
    if default is not None:
        result.add(default)

    return result


def get_new_font_name(fonts: Iterable[str]) -> str:
    """
    Generates a new unique font name to avoid conflicts with existing fonts in the PDF.

    This function inspects existing AcroForm resource keys that exactly match `/F`
    followed by one or more ASCII decimal digits and returns the lowest unused
    numbered key with the same prefix. Other resource names are left unchanged
    and do not reserve a number.

    Args:
        fonts (Iterable[str]): The names of the existing fonts in the PDF.

    Returns:
        str: A new unique font name.
    """
    existing = set()
    for key in fonts:
        if isinstance(key, str) and fullmatch(rf"{FONT_NAME_PREFIX}[0-9]+", key):
            existing.add(int(key[len(FONT_NAME_PREFIX) :]))

    n = 1
    while n in existing:
        n += 1
    return f"{FONT_NAME_PREFIX}{n}"


def _read_font_name(
    default_appearance: object, ignore_trailing_operands: bool = False
) -> Optional[str]:
    """
    Reads the name of the font that a default appearance sets.

    Viewers compare names by their bytes, so a name that isn't UTF-8 gets
    surrogates for its bytes, as pikepdf reads it, and differs from every other
    name. pypdf reads such a name in another encoding, so it can be the same
    text as another name.

    Args:
        default_appearance (object): The `/DA` value.
        ignore_trailing_operands (bool): Whether to read a `/DA` that ends
            with operands that no operator uses, such as `/F1 12 Tf 0 g 0 0`,
            without those operands. Defaults to False.

    Returns:
        Optional[str]: The name, such as `/My Font`, or None when the `/DA`
            sets no font or writes it without a slash, so it isn't a name.
    """
    text = read_default_appearance(default_appearance, ignore_trailing_operands).font
    if text is None or not text.startswith("/"):
        return None

    if isinstance(default_appearance, bytes):
        name = text.encode("latin-1")
    else:
        try:
            name = encode_pdfdocencoding(text)
        except UnicodeEncodeError:
            name = text.encode("utf-8", "replace")
    return NameObject.unnumber(name).decode("utf-8", "surrogateescape")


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
            # a /DA with a font operator that can't be read is left as it is;
            # extra operands at the end are kept
            with suppress(ValueError):
                # written as a PDF name, such as with #20 for a space
                new_name = NameObject(renamed[name]).renumber().decode()
                result = change_font(
                    get_entry(obj, DA), new_name, ignore_trailing_operands=True
                )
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


def rename_undecodable_fonts(stream: bytes, pdf: PdfReader | PdfWriter) -> bytes:
    """
    Renames the fonts of a PDF whose names aren't UTF-8.

    pypdf reads such a name in another encoding and writes it in UTF-8, so it
    isn't the name that fields use anymore, and it can become the name of
    another font, which is lost. They get unused names such as `/F2`, and so
    do the default appearances that name them. They are renamed with pikepdf,
    which keeps the bytes of names.

    Args:
        stream (bytes): The PDF.
        pdf (PdfReader | PdfWriter): The PDF, as pypdf reads it. A name that
            isn't UTF-8 has characters that aren't ASCII when pypdf reads it,
            so without any, there are none to rename.

    Returns:
        bytes: The PDF with its fonts renamed, or `stream` when there are none
            to rename.
    """
    if all(name.isascii() for name in get_form_fonts(pdf)):
        return stream

    with Pdf.open(BytesIO(stream)) as file:
        acroform = file.Root[AcroForm]
        fonts = dict(acroform[DR][Font].items())
        # file.objects doesn't have the ones that aren't objects of their own
        direct = (
            each
            for each in (
                acroform,
                *(annot for page in file.pages for annot in page.get(Annots, [])),
            )
            if isinstance(each, Dictionary) and not each.is_indirect
        )
        used = [
            (obj, _read_font_name(bytes(obj[DA]), ignore_trailing_operands=True))
            for obj in (*file.objects, *direct)
            if isinstance(obj, Dictionary) and isinstance(obj.get(DA), String)
        ]

        names = {*fonts, *(name for _, name in used if name is not None)}
        renamed = {}
        for name in fonts:
            # surrogates are bytes that aren't UTF-8
            if any("\udc80" <= each <= "\udcff" for each in name):
                renamed[name] = get_new_font_name(names)
                names.add(renamed[name])
        if not renamed:
            return stream

        for obj, name in used:
            if name in renamed:
                # a /DA with a font operator that can't be read is left as it
                # is; extra operands at the end are kept
                with suppress(ValueError):
                    result = change_font(
                        bytes(obj[DA]), renamed[name], ignore_trailing_operands=True
                    )
                    obj[DA] = String(result)
        # new dictionaries, since pages can share the ones it has
        acroform[DR] = Dictionary(
            {
                Font: Dictionary(
                    {renamed.get(name, name): font for name, font in fonts.items()}
                )
            }
        )
        with BytesIO() as f:
            file.save(f, deterministic_id=True)
            return f.getvalue()
