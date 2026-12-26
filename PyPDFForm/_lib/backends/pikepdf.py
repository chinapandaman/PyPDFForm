"""Own qpdf documents and their serialization."""

from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from typing import TYPE_CHECKING, cast
from warnings import catch_warnings, filterwarnings

from pikepdf import Dictionary, PasswordError, Pdf, PdfError

from ..core.errors import OutputError, UnsupportedFeatureError, translate

if TYPE_CHECKING:
    from collections.abc import Mapping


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


def copy_dictionary(value: object) -> Dictionary:
    """
    Copies a dictionary that others can share, so the copy can be changed.

    Args:
        value (object): The resolved value.

    Returns:
        Dictionary: A direct copy, empty when the value isn't a dictionary.
    """
    if not isinstance(value, Dictionary):
        return Dictionary()
    # pikepdf accepts its own dictionaries but only declares a Mapping input.
    return Dictionary(cast("Mapping[str, object]", value))
