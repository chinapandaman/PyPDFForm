# -*- coding: utf-8 -*-
"""
Keep a PDF's encryption when PyPDFForm writes it.

Some PDFs are encrypted with an empty user password and an owner password.
Anyone can open them, but their permissions can forbid printing or copying
text. pypdf opens such a PDF with the empty password, but writes it without
encryption, so the permissions would be lost.

To keep them, a wrapper stores the encryption of its template as a tiny empty
PDF that is encrypted the same way. `encrypt` then writes the wrapper's output
with that encryption, as the last step of `PdfWrapper.read()`.

pikepdf does the encrypting. It keeps the owner password, the permissions, and
the first file identifier, which most encryption keys are made from, without
needing to know the owner password.
"""

from functools import lru_cache
from io import BytesIO
from typing import Optional
from warnings import catch_warnings, filterwarnings

from pikepdf import Object, PasswordError, Pdf, StreamDecodeLevel

from .constants import ID, Encrypt


def get_encryption(pdf: bytes) -> Optional[bytes]:
    """
    Gets a PDF's encryption, so it can be kept when the PDF is written.

    The encryption is returned as an empty PDF that is encrypted the same way
    as `pdf`, with the same owner password, permissions, and first file
    identifier. It is only a few hundred bytes, so a wrapper can keep it.

    An encrypted PDF always has `/Encrypt` in its bytes, because it is in the
    trailer, which is never compressed or encrypted. So a PDF without it is
    skipped without being opened.

    Args:
        pdf (bytes): The PDF, such as a wrapper's template. It can be empty.

    Returns:
        Optional[bytes]: An empty PDF encrypted the same way as `pdf`, or None
            when `pdf` isn't encrypted.
    """
    if Encrypt.encode() not in pdf:
        return None

    return _get_encryption(pdf)


@lru_cache(maxsize=8)
def _get_encryption(pdf: bytes) -> Optional[bytes]:
    """
    Gets the encryption of a PDF that has `/Encrypt` in its bytes.

    The result is cached using lru_cache for performance.

    Args:
        pdf (bytes): The PDF.

    Returns:
        Optional[bytes]: An empty PDF encrypted the same way as `pdf`, or None
            when `pdf` isn't encrypted. None too when `pdf` needs a password
            to open, so that pypdf raises its usual error when the wrapper
            reads the PDF.
    """
    try:
        file = Pdf.open(BytesIO(pdf))
    except PasswordError:
        return None

    with file:
        if not file.is_encrypted:
            return None

        with Pdf.new() as empty, _to_json(empty) as json:
            return _save_with_content(file, json)


def encrypt(pdf: bytes, encryption: Optional[bytes]) -> bytes:
    """
    Encrypts a PDF the same way as another PDF.

    The result has the content of `pdf` and the encryption of `encryption`,
    including its owner password and permissions. A PDF that is already
    encrypted, such as a template that nothing changed, is returned as it is.

    The bytes of an encrypted PDF can differ each time it is written, because
    its second file identifier is new each time, and AES encryption is
    random. Its content stays the same.

    Args:
        pdf (bytes): The PDF to encrypt.
        encryption (Optional[bytes]): A PDF that is encrypted the way the
            result should be, such as one from `get_encryption`, or None.

    Returns:
        bytes: `pdf` encrypted the same way as `encryption`. `pdf` itself
            when it is already encrypted, or when `encryption` is None.
    """
    if encryption is None:
        return pdf

    return _encrypt(pdf, encryption)


@lru_cache(maxsize=1)
def _encrypt(pdf: bytes, encryption: bytes) -> bytes:
    """
    Encrypts a PDF the same way as another PDF, as `encrypt` describes.

    Only the last result is cached using lru_cache. So reading a PDF and then
    writing it encrypts it once, and both give the same bytes. A bigger cache
    would keep several large outputs in memory.

    Args:
        pdf (bytes): The PDF to encrypt.
        encryption (bytes): A PDF that is encrypted the way the result should
            be.

    Returns:
        bytes: `pdf` encrypted the same way as `encryption`, or `pdf` itself
            when it is already encrypted.
    """
    with Pdf.open(BytesIO(pdf)) as content:
        if content.is_encrypted:
            return pdf

        json = _to_json(content)

    # the content is closed first, so it isn't in memory while the result is
    # saved
    with json, Pdf.open(BytesIO(encryption)) as file:
        return _save_with_content(file, json)


def _to_json(pdf: Pdf) -> BytesIO:
    """
    Writes a PDF as qpdf JSON, which `_save_with_content` reads.

    Streams keep their compressed data, so they aren't compressed again when
    the result is saved.

    Args:
        pdf (Pdf): The PDF.

    Returns:
        BytesIO: The JSON, ready to be read from the start.
    """
    json = BytesIO()
    pdf.write_qpdf_json(json, decode_level=StreamDecodeLevel.none)
    json.seek(0)
    return json


def _save_with_content(file: Pdf, json: BytesIO) -> bytes:
    """
    Saves an encrypted PDF with the content of another PDF instead of its own.

    Every object in `json` replaces the object with the same number in
    `file`, and `file`'s trailer is replaced too. The trailer holds the
    encryption settings and the file identifiers, so they are copied out
    first and put back afterwards. pikepdf then saves `file` with its
    encryption kept. Objects that only `file` had are dropped, since nothing
    refers to them anymore.

    Args:
        file (Pdf): The encrypted PDF, opened with the empty password.
        json (BytesIO): The content, from `_to_json`. It must stay open until
            this returns, because pikepdf reads stream data from it while
            saving.

    Returns:
        bytes: The content, encrypted the same way as `file`.
    """
    # Copied out first, because the content's objects can reuse their object
    # numbers. Only a template can be missing file identifiers: pikepdf adds
    # them to every carrier it saves. When a template is passed in, the
    # content is a new empty PDF, which has no file identifiers either.
    kept = {
        key: Object.parse(file.trailer[key].unparse(resolved=True))
        for key in (Encrypt, ID)
        if key in file.trailer
    }

    with BytesIO() as f, catch_warnings():
        file.update_from_qpdf_json(json)
        for key, value in kept.items():
            file.trailer[key] = value

        # pikepdf counts the form's widgets from before the content replaced
        # them, so it warns about widgets that the form doesn't list, though
        # the saved PDF has none
        filterwarnings("ignore", message=".*/AcroForm.*")
        file.save(f, encryption=True)
        return f.getvalue()
