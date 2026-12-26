"""
Split a PDF into single-page PDFs that keep their annotations, fields and
form fonts, from one read of the PDF.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from pypdf.generic import ArrayObject, DictionaryObject, NameObject

from ..backends.pypdf.adapter import new_pdf, read_pdf, reading_pdf, write_pdf
from ..core.pdf_names import Annots, B, Parent
from ..pdf.copying.clone import ClonePlan
from ..pdf.copying.destinations import NamedDestinations
from ..pdf.copying.documents import (
    copy_extensions,
    copy_form_fonts,
    guard_extensions,
    guard_fonts,
)
from ..pdf.copying.sources import SourceCopies
from ..pdf.versions import read_catalog_version

if TYPE_CHECKING:
    from pypdf.generic import IndirectObject

    from ..pdf.form_fonts import PageFonts


class PageSplitter:
    """
    Splits a PDF into single-page PDF streams that keep their annotations.

    The PDF is read once, when the splitter is made, and each page is built
    from that read when it is asked for. Each page is copied without its
    `/Parent` or article beads (`/B`), and its annotations are cloned by a
    `ClonePlan` for that page, through working copies that `SourceCopies`
    keeps for that page's output. So the read PDF never changes, and building
    one page doesn't build the others. The page itself is checked by the same
    rules, so an excluded page reached from it, for example through a page
    action, is not copied either. The stream does not contain the source
    catalog, so document-level structures such as the AcroForm dictionary are
    not copied, except for the AcroForm font resources that `page_fonts`
    chooses, which are checked too, and the developer extensions, as
    `copy_extensions` describes. Nor are the names of destinations, so a link
    or GoTo action that names its destination gets the destination itself.
    The pages share one lookup of those names, which is read only when a page
    has such a link.

    Attributes:
        reader (PdfReader): The read PDF, which building pages never changes,
            so other values can be read from it too.
        page_count (int): The number of pages.
        catalog_version (str | None): The version that the catalog declares, as
            `get_catalog_version` reads it.
    """

    @reading_pdf()
    def __init__(
        self,
        pdf: bytes,
        get_full_name: Callable[[DictionaryObject], str] | None = None,
        page_fonts: "PageFonts | None" = None,
    ) -> None:
        """
        Reads a PDF to split.

        Args:
            pdf (bytes): The PDF as a bytes stream.
            get_full_name (Callable[[DictionaryObject], str] | None): Gives
                the full name of a field with a name, for a `ParentCycleError`'s
                `full_name_message`, as `ClonePlan` describes. Defaults to None.
            page_fonts (PageFonts | None): Chooses the fonts that each page
                keeps. Defaults to no fonts.
        """
        super().__init__()
        self.reader = read_pdf(pdf)
        self._get_full_name = get_full_name
        self._page_fonts = page_fonts
        self._destinations = NamedDestinations(self.reader)
        self.page_count = len(self.reader.pages)
        self.catalog_version = read_catalog_version(self.reader)

    @reading_pdf()
    def get_page_stream(self, index: int) -> bytes:
        """
        Builds the single-page PDF of one page.

        Args:
            index (int): The page's 0-based index.

        Returns:
            bytes: The single-page PDF stream.

        Raises:
            ValueError: If the page or one of its annotations refers to content
                of another page in a way that cannot be removed, or a field
                shared with another page has a `/Parent` cycle before an entry
                it inherits, which raises a `ParentCycleError`.
        """
        writer = new_pdf()
        source = SourceCopies(self.reader)
        page = source.copy_page(index)
        reference = cast("IndirectObject", page.indirect_reference)
        plan = ClonePlan(
            source,
            writer,
            {reference.idnum: reference},
            get_full_name=self._get_full_name,
            destinations=self._destinations,
        )
        plan.guard(page, "", index + 1, (Parent, Annots, B))
        for key in (Annots, B):
            if key in page:
                del page[key]

        output_page = writer.add_page(page)
        guard_extensions(source, plan, index + 1)
        copy_extensions([source], writer)
        annotations = plan.clone_annotations()[index]
        if annotations:
            output_page[NameObject(Annots)] = ArrayObject(annotations)
        if self._page_fonts is not None:
            names = self._page_fonts.keep(self.reader, writer)
            guard_fonts(source, plan, index + 1, names)
            copy_form_fonts([source], writer, names)

        return write_pdf(writer)
