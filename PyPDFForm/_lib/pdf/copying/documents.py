"""
Copy whole documents: merge PDFs, keeping their annotations, form fonts and
developer extensions, and copy the form fonts and extensions that the pages
of one PDF need.
"""

from collections.abc import Container, Sequence
from typing import cast

from pypdf import PageObject, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
)

from ...backends.pypdf.adapter import (
    add_object,
    get_array,
    get_content_digest,
    get_dictionary,
    get_entry,
    new_pdf,
    read_pdf,
    write_pdf,
)
from ...core.pdf_names import (
    DR,
    AcroForm,
    Annots,
    B,
    BaseVersion,
    ExtensionLevel,
    Extensions,
    Fields,
    Font,
    Parent,
    Version,
)
from ..objects import get_form_fonts
from ..versions import get_newest_version, read_version_entry, version_number
from .clone import ClonePlan
from .sources import SourceCopies


def map_page_references(
    source_pages: Sequence[PageObject],
    writer_pages: Sequence[PageObject],
) -> dict[int, IndirectObject]:
    """
    Maps source pages to the writer pages that take their place.

    Pages are paired in order. Source pages without a matching writer page are
    left unmapped.

    Args:
        source_pages (Sequence[PageObject]): The pages of a source PDF.
        writer_pages (Sequence[PageObject]): The writer pages, in the same order
            as their source pages.

    Returns:
        dict[int, IndirectObject]: Writer page references keyed by the object
            numbers of their source pages.
    """
    return {
        cast("IndirectObject", source.indirect_reference).idnum: cast(
            "IndirectObject", target.indirect_reference
        )
        for source, target in zip(source_pages, writer_pages, strict=False)
    }


def append_annotations(plan: ClonePlan, pages: Sequence[PageObject]) -> None:
    """Append each source page's selected annotations to its destination."""
    for page, annotations in zip(pages, plan.clone_annotations(), strict=True):
        page[NameObject(Annots)] = ArrayObject([*get_array(page, Annots), *annotations])


def guard_fonts(
    source: SourceCopies,
    plan: ClonePlan,
    page_number: int | None,
    names: Container[str] | None = None,
) -> None:
    """Check references in the form fonts selected for extraction or merge."""
    for name, font in get_form_fonts(source.root_object).items():
        if names is None or name in names:
            path = f"{AcroForm}{DR}{Font}{name}"
            plan.guard(cast("DictionaryObject", font.get_object()), path, page_number)


def guard_extensions(
    source: SourceCopies, plan: ClonePlan, page_number: int | None
) -> None:
    """Apply the page mapping to references in developer extensions."""
    extensions = get_dictionary(source.root_object, Extensions)
    if extensions is not None:
        plan.guard(extensions, Extensions, page_number)


def copy_form_fonts(
    sources: Sequence[SourceCopies],
    output: PdfWriter,
    names: Container[str] | None = None,
) -> None:
    """
    Copies the AcroForm font resources of PDFs into an output PDF.

    A name that several PDFs have must be the same font in each, as
    `FontNames` makes sure of for forms. A font that PDFs have under several
    names is copied once. An output without fonts gets no AcroForm.

    Args:
        sources (Sequence[SourceCopies]): The working copies of the PDFs,
            which the fonts are copied through.
        output (PdfWriter): The output PDF, which has no AcroForm.
        names (Container[str] | None): The names of the fonts to copy.
            Defaults to all of them.
    """
    fonts = DictionaryObject()
    copies: dict[bytes, IndirectObject] = {}
    for source in sources:
        for name, font in get_form_fonts(source.root_object).items():
            if name in fonts or (names is not None and name not in names):
                continue
            fonts[NameObject(name)] = _copy_font(font, output, copies)

    if fonts:
        output.root_object[NameObject(AcroForm)] = DictionaryObject(
            {
                NameObject(Fields): ArrayObject(),
                NameObject(DR): DictionaryObject({NameObject(Font): fonts}),
            }
        )


def _copy_font(
    font: PdfObject, output: PdfWriter, copies: dict[bytes, IndirectObject]
) -> IndirectObject:
    """
    Copies a font into an output PDF, once for each content.

    Args:
        font (PdfObject): The font, as a form's fonts hold it.
        output (PdfWriter): The output PDF.
        copies (dict[bytes, IndirectObject]): The fonts already copied, by
            the digest of their content, which the copy is added to.

    Returns:
        IndirectObject: The copy, or an earlier copy of the same content.
    """
    digest = get_content_digest(font)
    if digest not in copies:
        copy = font.clone(output)
        copies[digest] = (
            copy if isinstance(copy, IndirectObject) else add_object(output, copy)
        )
    return copies[digest]


def copy_extensions(sources: Sequence[SourceCopies], output: PdfWriter) -> None:
    """
    Copies the developer extensions of PDFs into an output PDF.

    A catalog's `/Extensions` lists the extensions that a PDF needs on top of
    its version, by developer prefix, such as Adobe's `/ADBE` level 8 for
    AES-256 encryption. A PDF made of new pages has a catalog of its own, so
    this keeps them.

    Under a prefix, an entry is one extension's dictionary, or in PDF 2.0 an
    array of them. Which ones the output keeps depends on their base version:

    - PDF 2.0 or later: each level is a separate extension, such as ISO's
      32003 and 24064, so every level is kept.
    - Older versions: a higher level replaces a lower one, as Adobe's do, so
      only the highest is kept.

    Of entries for the same extension, the output keeps the highest, as
    `_get_extension_level` compares them, and of equal ones the first PDF's.
    A prefix that ends up with several entries, or that a PDF lists as an
    array, gets an array.

    Args:
        sources (Sequence[SourceCopies]): The working copies of the PDFs,
            which the extensions are copied through.
        output (PdfWriter): The output PDF, which has no `/Extensions`.
    """
    kept: dict[str, dict[int | None, tuple]] = {}
    arrays = set()
    for source in sources:
        extensions = get_dictionary(source.root_object, Extensions)
        for prefix, value in (extensions or {}).items():
            value = value.get_object()
            if isinstance(value, ArrayObject):
                arrays.add(prefix)
            _keep_highest_levels(kept.setdefault(prefix, {}), value)

    result = DictionaryObject()
    for prefix, entries in kept.items():
        values = [entry.clone(output) for _, entry in entries.values()]
        if len(values) == 1 and prefix not in arrays:
            result[NameObject(prefix)] = values[0]
        elif values:
            result[NameObject(prefix)] = ArrayObject(values)
    if result:
        output.root_object[NameObject(Extensions)] = result


def _keep_highest_levels(entries: dict[int | None, tuple], value: PdfObject) -> None:
    """
    Keeps the highest entry for each extension of one developer prefix.

    Args:
        entries (dict[int | None, tuple]): The level and dictionary of the
            highest entry kept for each extension, by its level for PDF 2.0
            or later, and None for older ones, updated in place.
        value (PdfObject): The prefix's entry in an `/Extensions`, a
            dictionary or an array of them.
    """
    for entry in value if isinstance(value, ArrayObject) else [value]:
        entry = entry.get_object()
        if not isinstance(entry, DictionaryObject):
            continue
        level = _get_extension_level(entry)
        # (2, 0) is PDF 2.0; all older levels are one extension
        key = level[1] if level[0] >= (2, 0) else None
        if key not in entries or level > entries[key][0]:
            entries[key] = (level, entry)


def _get_extension_level(entry: DictionaryObject) -> tuple:
    """
    Gets how high a developer extension is.

    Args:
        entry (DictionaryObject): The extension's dictionary, with a
            `/BaseVersion`, such as `/1.7`, and an `/ExtensionLevel`, such
            as 8.

    Returns:
        tuple: The base version's numbers and the extension level, such as
            `((1, 7), 8)`, which compare in that order. A base version that
            is missing or isn't a version gives `()`, and a missing level 0,
            so they are the lowest.
    """
    base = get_entry(entry, BaseVersion)
    level = get_entry(entry, ExtensionLevel)
    return (
        (version_number(base[1:]) if isinstance(base, NameObject) else None) or (),
        int(level) if isinstance(level, NumberObject) else 0,
    )


def merge_pdfs(pdf_list: list[bytes]) -> bytes:
    """
    Merges a list of PDF byte streams into a single PDF byte stream.

    Each input has one plan for its pages, annotations, fields and calculation
    order. Allocate that input's pages first so forward links have destinations.
    Copy all inputs into the same writer so shared objects need only one
    translation and no intermediate PDF has to be read back. The merged
    catalog has no names of destinations, so a link or GoTo action that names
    its destination gets the destination itself, at its page in the merged PDF.

    Args:
        pdf_list (list[bytes]): The PDFs in merge order. Merge skips empty
            entries but counts them when reporting input numbers in errors.

    Returns:
        bytes: The merged PDF, with the inputs' form fonts, extensions and
            newest catalog version.

    Raises:
        UnsupportedFeatureError: If a field list or calculation order has
            invalid types, or copied content refers to the source page tree
            or indirect AcroForm.
    """
    output = new_pdf()
    sources = []
    plans = []
    for number, pdf in enumerate(pdf_list, 1):
        if not pdf:
            continue
        source = SourceCopies(read_pdf(pdf))
        sources.append(source)
        pages = [output.add_blank_page(1, 1) for _ in source.reader.pages]
        plan = ClonePlan(
            source,
            output,
            map_page_references(source.reader.pages, pages),
            input_number=number,
        )
        plans.append((plan, pages))
        guard_fonts(source, plan, None)
        guard_extensions(source, plan, None)
        for index, page in enumerate(pages):
            original = source.copy_page(index)
            contents = DictionaryObject(
                {
                    key: value
                    for key, value in original.items()
                    if key not in (Parent, Annots, B, "/StructParents")
                }
            )
            plan.guard(contents, "", index + 1)
            parent = page.raw_get(Parent)
            page.clear()
            page.update(contents.clone(output))
            page[NameObject(Parent)] = parent

    # Preserve the empty outline root previously created by PdfWriter.append.
    output.get_outline_root()
    copy_form_fonts(sources, output)
    copy_extensions(sources, output)
    # an override of an older header; the output keeps the newest one
    version = get_newest_version(
        [read_version_entry(source.reader) for source in sources]
    )
    if version is not None:
        output.root_object[NameObject(Version)] = NameObject(f"/{version}")

    for plan, pages in plans:
        append_annotations(plan, pages)
        plan.append_fields()

    return write_pdf(output)
