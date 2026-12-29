"""
Keeps the fonts of the fields of PDFs that are opened, merged, split into
pages, or given a new font.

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
no font of its PDF doesn't become a font of another PDF either. An annotation
that has fonts of its own, such as a free text annotation, gets the same new
names in its `/DR`, so its `/DA` still names its own font.

`PageSplitter` keeps the font resources that the fields of each page use,
and the registered ones, as `PageFonts` chooses them.

Viewers compare names by their bytes, and pypdf changes the bytes of names that
aren't UTF-8 whenever it writes a PDF, so `load_form` renames those fonts, and
the other resources that content streams use, as `resources.content_names`
describes, when a PDF is opened, before pypdf writes it.

A `/DA` can name more than one font. Viewers use the one in effect at the end,
and the `font` property reads the last one, which can be another font, such as
`/F2` in `/F1 12 Tf q /F2 18 Tf Q 0 g`. So merging, extracting pages, and
registering a font count every font that a `/DA` names. They read and rename
fonts the relaxed way that `default_appearance.syntax` describes, since viewers
such as Poppler still use the font of some broken `/DA` strings, such as
`/F1 12 Tf {0} 0 g`.
"""

from collections.abc import Iterable
from contextlib import suppress
from typing import NamedTuple

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ByteStringObject,
    DictionaryObject,
    NameObject,
    TextStringObject,
)

from ..backends.pikepdf import decrypt
from ..backends.pypdf.adapter import (
    get_array,
    get_content_digest,
    get_dictionary,
    get_entry,
    read_pdf,
    reading_pdf,
)
from ..backends.pypdf.encryption import get_encryption
from ..core.cache import cached
from ..core.constants import DEFAULT_FONT, FONT_NAME_PREFIX, PUSHBUTTON
from ..core.pdf_names import (
    DA,
    DR,
    FT,
    AcroForm,
    Annots,
    BaseFont,
    Btn,
    Font,
    FontDescriptor,
    Sig,
    Subtype,
    Widget,
)
from .default_appearance.edits import rename_fonts
from .default_appearance.reads import read_font_names
from .fields.graph import FieldGraph, is_widget_annotation
from .fields.inheritance import resolve_inherited_entry
from .fields.inline import share_inline_fields
from .fields.signatures import find_signed_fields
from .fields.types import check_field_flag
from .objects import get_form_font_dictionary, get_form_fonts
from .resources.detection import get_new_name, has_non_ascii_resource_names
from .resources.renames import rename_resources
from .versions import get_version, set_version

_HELVETICA_NAME = "/Helv"
_MISSING_FONT_PREFIX = "/Missing"


class KeptFonts(NamedTuple):
    """
    What `FontNames.keep` did to a PDF.

    Attributes:
        renamed (dict[str, str]): The new name of each font it renamed, by its
            name before.
        changed (bool): Whether it changed the PDF.
    """

    renamed: dict[str, str]
    changed: bool


class _NamedFont(NamedTuple):
    """
    The font that a name is in a PDF.

    Attributes:
        digest (bytes | None): The digest of the font's content, or None for
            a name that fields use but is no font of their PDF.
        helvetica (bool): Whether the font is the standard Helvetica, which
            isn't embedded.
    """

    digest: bytes | None
    helvetica: bool


_MISSING = _NamedFont(None, False)


class FontNames:
    """
    The names of the fonts of PDFs that are merged, each the name of one font.

    Attributes:
        fonts (dict[str, _NamedFont]): The font that each name is in the PDFs
            so far.
    """

    def __init__(self) -> None:
        """
        Initializes the names, of no PDF yet.
        """
        super().__init__()
        self.fonts: dict[str, _NamedFont] = {}

    def keep(self, writer: PdfWriter, graph: FieldGraph) -> KeptFonts:
        """
        Changes a PDF so that its fields keep their fonts in the merged PDF.

        A font whose name is another font in an earlier PDF is renamed, as
        `_give` describes, and so are the default appearances that name it,
        as `rename_fonts` renames them. An annotation that has a font of that
        name of its own, which PDFNet looks its `/DA` up in first, gets it
        renamed too, so its `/DA` still names its own font.

        A name that is no font of its PDF, such as a missing `/Arial`, is drawn
        in a font that the viewer chooses, so it is no font in the merged PDF
        either. The exception is `/Helv`, which can become the standard
        Helvetica of another PDF. That is the font it stands for, and created
        fields use it in a PDF without fonts.

        Fields that use the AcroForm's `/DA` get it as their own, since the
        merged PDF has none.

        Args:
            writer (PdfWriter): The PDF.
            graph (FieldGraph): Its fields before renaming.

        Returns:
            KeptFonts: The fonts that were renamed, and whether the PDF
                changed.
        """
        changed = _write_document_default(_get_document_default(writer), graph)
        used = _get_used_fonts(writer, graph)
        fonts = {
            name: _NamedFont(get_content_digest(font), _is_helvetica(font.get_object()))
            for name, font in get_form_fonts(writer.root_object).items()
        }
        for _, names in used:
            for name in names:
                fonts.setdefault(name, _MISSING)
        # the names of the fonts that annotations have of their own
        local = {name for obj, _ in used for name in _get_annotation_fonts(obj) or ()}

        renamed = {}
        for name, font in fonts.items():
            if self._collides(name, font):
                renamed[name] = self._give(font, fonts, local)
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
        return not (name == _HELVETICA_NAME and one_missing and one_helvetica)

    def _give(
        self, font: _NamedFont, own: dict[str, _NamedFont], local: set[str]
    ) -> str:
        """
        Gives a font a name that is no other font.

        It is the name that an earlier PDF has for the font, or else the next
        unused name such as `/F2`. A name of this PDF isn't used, since the
        appearances of its fields can have the fonts of the PDF too, and
        neither is the name of a font that an annotation has of its own,
        since the annotation's fonts are renamed too. A missing font gets a
        name that fonts registered later don't get.

        Args:
            font (_NamedFont): The font.
            own (dict[str, _NamedFont]): The fonts of its PDF, by name.
            local (set[str]): The names of the fonts that annotations of its
                PDF have of their own.

        Returns:
            str: The name.
        """
        names = {*self.fonts, *own, *local}
        if font == _MISSING:
            number = 1
            while f"{_MISSING_FONT_PREFIX}{number}" in names:
                number += 1
            return f"{_MISSING_FONT_PREFIX}{number}"

        # a default appearance can't have a NUL in a name
        known = (
            name
            for name, other in self.fonts.items()
            if other == font
            and name not in own
            and name not in local
            and "\x00" not in name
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
        registered (frozenset[str]): The names of the registered fonts, which
            every page keeps.
    """

    def __init__(self, registered: frozenset[str]) -> None:
        """
        Initializes the fonts.

        Args:
            registered (frozenset[str]): The names of the registered fonts.
        """
        super().__init__()
        self.registered = registered

    def keep(self, reader: PdfReader, writer: PdfWriter) -> set[str]:
        """
        Chooses the fonts of a page, whose fields then keep their fonts.

        Fields that show text and use the AcroForm's `/DA` get it as their own,
        since the page has none. The fonts of each such widget are the ones
        that its `/DA` names, or else the nearest field's above it, so a font
        that only overridden fields name isn't kept. Fields that don't show
        text, such as checkboxes, use no font, even with a `/DA` of their own.

        Args:
            reader (PdfReader): The PDF that the page is extracted from.
            writer (PdfWriter): The PDF of the page, with its annotations.

        Returns:
            set[str]: The names of the registered fonts and the fonts that the
                page's fields and annotations use.
        """
        default = _get_document_default(reader)
        _write_document_default(default, FieldGraph.discover(writer), text_only=True)
        names = set(self.registered)
        for page in writer.pages:
            for each in get_array(page, Annots):
                names.update(_get_effective_fonts(each.get_object()))

        return names


def _get_effective_fonts(annot: DictionaryObject) -> list[str]:
    """
    Gets the names of the fonts that a widget or other annotation uses.

    These are the fonts that its `/DA` names, as `read_font_names` reads them.
    A widget of a field that doesn't show text, such as a checkbox, uses none.

    Args:
        annot (DictionaryObject): The annotation, such as a text annotation.

    Returns:
        list[str]: The names, or none, such as when its `/Parent` chain has a
            cycle before a `/DA` is found.
    """
    if not is_widget_annotation(annot):
        return read_font_names(get_entry(annot, DA))
    if not _shows_text(annot):
        return []
    try:
        return read_font_names(resolve_inherited_entry(annot, DA, None).value)
    except ValueError:
        return []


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
    default: object, graph: FieldGraph, text_only: bool = False
) -> bool:
    """
    Writes the document's default appearance to the fields that use it.

    Args:
        default (object): The AcroForm's `/DA` value, as
            `_get_document_default` gets it. One that isn't a string is left
            out.
        graph (FieldGraph): The fields of the output PDF.
        text_only (bool): Whether to leave out fields that don't show text, such
            as checkboxes. Defaults to False.

    Returns:
        bool: Whether a field got it.
    """
    result = False
    if isinstance(default, (TextStringObject, ByteStringObject)):
        for occurrence in graph.widgets:
            widget = occurrence.widget.obj
            if text_only and not _shows_text(widget):
                continue
            # a /Parent cycle, which has no /DA
            with suppress(ValueError):
                entry = resolve_inherited_entry(widget, DA, None)
                if entry.value is None:
                    entry.target[NameObject(DA)] = default
                    result = True

    return result


def _get_used_fonts(
    writer: PdfWriter, graph: FieldGraph
) -> list[tuple[DictionaryObject, list[str]]]:
    """
    Gets the names of the fonts that fields and annotations use.

    These are the fonts that their `/DA` strings name, as `read_font_names`
    reads them, even from a broken `/DA` that viewers can still read.

    Args:
        writer (PdfWriter): The PDF.
        graph (FieldGraph): The fields of this writer.

    Returns:
        list[tuple[DictionaryObject, list[str]]]: Each field, widget, or other
            annotation whose own `/DA` names a font, such as a text
            annotation, and the names, as `get_form_fonts` gives them.
    """
    objects = [node.obj for node in graph.nodes.values()]
    for page in writer.pages:
        objects.extend(each.get_object() for each in get_array(page, Annots))

    result: dict[int, tuple[DictionaryObject, list[str]]] = {}
    for obj in objects:
        if isinstance(obj, DictionaryObject) and id(obj) not in result:
            names = read_font_names(get_entry(obj, DA))
            if names:
                result[id(obj)] = (obj, names)

    return list(result.values())


def _get_annotation_fonts(obj: DictionaryObject) -> DictionaryObject | None:
    """
    Gets the fonts that an annotation other than a widget has of its own.

    Such an annotation, such as a free text annotation, can have fonts in its
    `/DR`, which PDFNet looks its `/DA` up in first. Fields and widgets use
    the AcroForm's fonts, also when they have copies of their own.

    Args:
        obj (DictionaryObject): A field, widget, or other annotation.

    Returns:
        DictionaryObject | None: The fonts by name, or None for a field, a
            widget, or an annotation without fonts of its own.
    """
    subtype = get_entry(obj, Subtype)
    if not isinstance(subtype, NameObject) or subtype == Widget:
        return None
    resources = get_dictionary(obj, DR)
    return get_dictionary(resources, Font) if resources is not None else None


def get_font_names_in_use(writer: PdfWriter) -> set[str]:
    """
    Gets the names of the fonts that fields and annotations use.

    This includes the fonts of the AcroForm's own `/DA`, which fields without a
    `/DA` of their own use. A name can be missing from the AcroForm's fonts.
    Every font that a `/DA` names counts, as `read_font_names` reads them.

    Args:
        writer (PdfWriter): The PDF.

    Returns:
        set[str]: The names, such as `/F1`, as `get_form_fonts` gives them.
    """
    result = {
        name
        for _, names in _get_used_fonts(writer, FieldGraph.discover(writer))
        for name in names
    }
    result.update(read_font_names(_get_document_default(writer)))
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
    return get_new_name(fonts, FONT_NAME_PREFIX)


def _rename(
    writer: PdfWriter,
    used: list[tuple[DictionaryObject, list[str]]],
    renamed: dict[str, str],
) -> None:
    """
    Renames fonts of a PDF.

    The AcroForm gets new dictionaries of its fonts, since pages can share
    the ones it has. An annotation other than a widget that has some of the
    fonts of its own, such as a free text annotation, gets them renamed too,
    in a new copy of its `/DR`, so its `/DA` still names them.

    Args:
        writer (PdfWriter): The PDF.
        used (list[tuple[DictionaryObject, str]]): The fonts that fields and
            annotations use, as `_get_used_fonts` gives them.
        renamed (dict[str, str]): The new name of each font to rename.
    """
    # written as PDF names, such as with #20 for a space
    written = {
        name: NameObject(new_name).renumber().decode()
        for name, new_name in renamed.items()
    }
    for obj, names in used:
        if any(name in renamed for name in names):
            result = rename_fonts(get_entry(obj, DA), written)
            obj[NameObject(DA)] = (
                ByteStringObject(result)
                if isinstance(result, bytes)
                else TextStringObject(result)
            )
        # an annotation looks its /DA up in its own fonts first, so they get
        # the same new names, in a copy of its /DR that it doesn't share
        local = _get_annotation_fonts(obj)
        own = get_dictionary(obj, DR)
        if local is not None and own is not None and local.keys() & renamed.keys():
            resources = DictionaryObject(own)
            resources[NameObject(Font)] = DictionaryObject(
                {
                    NameObject(renamed.get(name, name)): font
                    for name, font in local.items()
                }
            )
            obj[NameObject(DR)] = resources

    fonts = get_form_fonts(writer.root_object)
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


class LoadedForm(NamedTuple):
    """
    A PDF that `load_form` prepared for a wrapper.

    Attributes:
        stream (bytes): The PDF stream, which isn't encrypted.
        encryption (bytes | None): The PDF's encryption, from
            `get_encryption`, or None when it isn't encrypted.
        original (bytes | None): The PDF's original bytes, when it is
            encrypted and nothing but decrypting changed it, so that
            `PdfWrapper.read()` can return them; otherwise None. Renaming
            resources or sharing inline fields changes it. Wrappers can
            share these bytes while the result is cached.
        signed (bool): Whether a field of the PDF holds a signature, as
            `find_signed_fields` finds them before any step changes the PDF.
    """

    stream: bytes
    encryption: bytes | None
    original: bytes | None
    signed: bool


@cached
@reading_pdf()
def load_form(pdf: bytes) -> LoadedForm:
    """
    Prepares a PDF that a wrapper is created from.

    An encrypted PDF is handled first. Its encryption is kept, as
    `get_encryption` describes, so that `PdfWrapper.read()` can encrypt the
    output the same way. Then the PDF is decrypted with pikepdf, as `decrypt`
    describes, since pypdf would scramble the parts that stay unencrypted,
    such as a signature's contents. Whether a field holds a signature is
    read from the decrypted PDF next, before any step changes it.

    The resources whose names aren't UTF-8, such as fonts, are renamed next,
    as `rename_undecodable_names` describes, since every later step that
    writes the PDF with pypdf would change their names. Inline fields are
    then shared with the field tree, as `share_inline_fields` describes. The
    header version of `pdf` is kept. pypdf reads the PDF once, and again only
    after a step changed it. The result can be reused while caching is enabled.

    Args:
        pdf (bytes): The PDF stream, which can be empty.

    Returns:
        LoadedForm: The PDF stream, or `pdf` when no step changes it, its
            encryption, its original bytes when nothing but decrypting
            changed it, and whether it is signed.
    """
    if not pdf:
        return LoadedForm(pdf, None, None, False)

    reader = read_pdf(pdf)
    encryption = get_encryption(reader)
    result = pdf
    if encryption is not None:
        result = decrypt(pdf)
        reader = read_pdf(result)
    signed = bool(find_signed_fields(FieldGraph.discover(reader)))

    renamed = rename_undecodable_names(result, reader)
    changed = renamed is not result
    if changed:
        result = renamed
        reader = read_pdf(result)
    if result is not pdf:
        result = set_version(result, get_version(result), get_version(pdf))

    shared = share_inline_fields(result, reader)
    changed = changed or shared is not result
    original = pdf if encryption is not None and not changed else None
    return LoadedForm(shared, encryption, original, signed)


def rename_undecodable_names(stream: bytes, pdf: PdfReader) -> bytes:
    """
    Renames the resources of a PDF whose names aren't UTF-8.

    pypdf reads such a name in another encoding and writes it in UTF-8, so it
    isn't the name that fields and content streams use anymore, and it can
    become the name of another resource, which is lost. These are the fonts
    of the AcroForm, which the default appearances of the form name, and the
    resources that content streams use, such as the fonts and images of pages
    and of appearance streams, as `ContentNames` finds them. Each gets an
    unused name of its kind, such as `/F2` for a font, as
    `RESOURCE_NAME_PREFIXES` gives them. A name gets the same new name
    everywhere, so an appearance stream that uses the AcroForm's fonts keeps
    them. The new name is none of the names that `ContentNames.get_names`
    gives, so a missing font stays missing, nor the name of a font of the
    AcroForm.

    `resources.renames.rename_resources` updates default appearances that name
    an AcroForm font, including those in inline fields and widgets. It finds
    them through `resources.renames._get_form_dictionaries`. An annotation that
    isn't a widget, such as a free text annotation, can have fonts of its own
    in its `/DR`, which PDFNet looks its default appearance up in first. Those
    fonts are renamed too, in its `/DR` and in its default appearance, which
    names its own font where it has one. The new name of a font of the
    AcroForm or of an annotation is none of the names of the AcroForm's
    fonts, nor of the fonts that fields, widgets, and annotations have of
    their own, nor a name that a default appearance of the form names, so a
    missing font stays missing there too. Fields and widgets use the
    AcroForm's fonts, also when they have copies of their own, which are left
    as they are. The AcroForm's other resources, such as `/Encoding`, are
    kept. Content streams are renamed as `ContentNames`
    describes, which keeps the names of the resources that a content stream
    that can't be read for sure can use. They are renamed with pikepdf, which
    keeps the bytes of names. `load_form` decrypts an encrypted PDF before
    this step.

    Args:
        stream (bytes): The PDF.
        pdf (PdfReader): The PDF, as pypdf reads it. A name that isn't UTF-8
            has characters that aren't ASCII when pypdf reads it, so without
            any, there are none to rename.

    Returns:
        bytes: The PDF with its resources renamed, or `stream` when there are
            none to rename.
    """
    # only the names, since reading every font raised the peak memory of
    # merging many forms
    fonts = get_form_font_dictionary(pdf.root_object)
    form_ascii = fonts is None or all(name.isascii() for name in fonts)
    if form_ascii and not has_non_ascii_resource_names(pdf):
        return stream

    return rename_resources(stream)
