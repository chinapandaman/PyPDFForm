# -*- coding: utf-8 -*-
"""Own qpdf documents, their serialization and appearance generation."""

from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from warnings import catch_warnings, filterwarnings

from pikepdf import PasswordError, Pdf, PdfError, PikepdfError, Stream, String

from .constants import AP, AS, V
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


def generate_appearances(data: bytes) -> bytes:
    """Generate and save appearances without changing the original field values."""
    with open_pdf(data) as pdf:
        _generate_appearance_streams(pdf)
        return save_pdf(pdf)


def _generate_appearance_streams(pdf: Pdf) -> None:
    """
    Generates appearances while preserving text streams and checkbox values.

    qpdf draws a stream value as empty text. Give it a temporary text string
    on the field, then restore the stream or remove the override if inherited.
    Leave streams qpdf cannot decode in place so it draws empty text.

    qpdf can replace a widget's custom value with `/Yes` or add a value to
    a widget that only had one on its parent. Restore the widget's own entry
    so that writing the PDF again selects the same appearance state.

    Args:
        pdf (Pdf): The PDF whose appearances to generate.
    """
    form = pdf.acroform
    values = []
    for field in form.fields:
        if field.is_text and isinstance(value := field.value, Stream):
            try:
                data = value.read_bytes()
            except (PikepdfError, ValueError):
                continue
            values.append((field.obj, field.obj.get(V)))
            field.obj[V] = String(data)
        elif field.is_checkbox:
            for annotation in form.get_annotations_for_field(field):
                widget = annotation.obj
                if AP not in widget and AS in widget:
                    values.append((widget, widget.get(V)))

    pdf.generate_appearance_streams()

    for widget, value in values:
        if value is not None:
            widget[V] = value
        elif V in widget:
            del widget[V]
