"""
Read and change the title of a PDF, in its document information.
"""

from pypdf import PdfReader

from ...backends.pypdf.adapter import edit_pdf, read_pdf, reading_pdf, write_pdf
from ...core.pdf_names import Title


def get_title(pdf: bytes) -> str | None:
    """
    Retrieves the title from a PDF's document metadata.

    Args:
        pdf (bytes): The PDF stream from which to retrieve the title.

    Returns:
        str | None: The document title, or None when no title is present.
    """
    return read_title(read_pdf(pdf)) if pdf else None


@reading_pdf()
def read_title(reader: PdfReader) -> str | None:
    """
    Reads the title from the document metadata of a PDF that is already read.

    Args:
        reader (PdfReader): The PDF.

    Returns:
        str | None: The document title, or None when no title is present. A
            title stored as another object is read as the text it refers to.
    """
    title = (reader.metadata or {}).get(Title)
    return str(title) if title is not None else None


def set_metadata(pdf: bytes, metadata: dict) -> bytes:
    """
    Merges metadata into a PDF's existing document metadata.

    Existing entries are retained unless the supplied mapping contains the
    same key, in which case the supplied value replaces the existing value.

    Args:
        pdf (bytes): The PDF stream whose metadata should be updated.
        metadata (dict): Metadata entries to add or replace.

    Returns:
        bytes: The PDF stream containing the merged metadata.
    """
    writer = edit_pdf(pdf)
    _metadata = writer.metadata or {}
    _metadata.update(metadata)
    writer.add_metadata(_metadata)

    return write_pdf(writer)


def set_title(pdf: bytes, title: str) -> bytes:
    """
    Sets a PDF's document title while preserving its other metadata.

    Args:
        pdf (bytes): The PDF stream whose title should be set.
        title (str): The document title to store in the PDF metadata.

    Returns:
        bytes: The PDF stream containing the updated title.
    """
    return set_metadata(pdf, {Title: title})
