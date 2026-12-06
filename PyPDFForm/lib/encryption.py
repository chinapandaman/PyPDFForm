# -*- coding: utf-8 -*-
"""
Keep a PDF's encryption when PyPDFForm writes it.

Some PDFs are encrypted with an empty user password and an owner password.
Anyone can open them, but their permissions can forbid printing or copying
text. pypdf can open them, but it writes them without encryption, so the
permissions would be lost.

The PDF spec also says that some parts of an encrypted PDF stay unencrypted:
a signature's `/Contents`, and the XMP metadata when `/EncryptMetadata` is
false. pypdf decrypts and encrypts these parts anyway, which scrambles them.
qpdf, which pikepdf uses, follows the spec.

So an encrypted PDF goes through three steps:

1. `get_encryption` keeps its encryption as a tiny empty PDF that is
   encrypted the same way.
2. `decrypt` decrypts it with pikepdf, so pypdf only ever reads a PDF that
   isn't encrypted.
3. `use_encryption` makes the last pypdf write of `PdfWrapper.read()`
   encrypt the output again with the kept encryption.

pypdf can only encrypt with a known owner password, and the owner password
is unknown. So `use_encryption` gives pypdf's writer the original encryption
through pypdf's private attributes. This keeps the cipher, such as RC4 or
AES, the owner password, and the permissions exactly as they were. pikepdf
can't do this, since it switches revision 4 from RC4 to AES.

Encrypting in a write that happens anyway is much faster than reading the
finished output back in to encrypt it.
"""

from functools import lru_cache
from io import BytesIO
from typing import Any, Optional, cast
from warnings import catch_warnings, filterwarnings

from pikepdf import Pdf
from pypdf import PasswordType, PdfReader, PdfWriter
from pypdf.generic import ArrayObject, BooleanObject, DictionaryObject, StreamObject

from .constants import (
    ID,
    XML,
    ByteRange,
    Contents,
    Encrypt,
    EncryptMetadata,
    Metadata,
    Subtype,
    Type,
)
from .utils import get_entry


def get_encryption(reader: PdfReader) -> Optional[bytes]:
    """
    Gets a PDF's encryption, so it can be kept when the PDF is written.

    Whether the PDF is encrypted comes from the trailer that pypdf parsed, so
    a key written with escaped characters, such as `/#45ncrypt`, counts too.

    Args:
        reader (PdfReader): The PDF, as pypdf reads it.

    Returns:
        Optional[bytes]: A tiny empty PDF encrypted the same way, or None when
            the PDF isn't encrypted. None too when it needs a password to
            open, so that pypdf raises its usual error when the PDF is read.
    """
    if not reader.is_encrypted or reader.decrypt("") == PasswordType.NOT_DECRYPTED:
        return None

    writer = PdfWriter()
    _use_encryption(writer, reader)
    with BytesIO() as f:
        writer.write(f)
        return f.getvalue()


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
    with Pdf.open(BytesIO(pdf)) as file, BytesIO() as f, catch_warnings():
        # handled by share_inline_fields and sync_acroform_fields
        filterwarnings("ignore", message=".*/AcroForm.*")
        file.save(f, deterministic_id=True, fix_metadata_version=False)
        return f.getvalue()


def use_encryption(writer: PdfWriter, encryption: bytes) -> None:
    """
    Makes a writer encrypt its PDF the same way as another PDF.

    The written PDF gets the encryption of `encryption`: the same cipher,
    owner password, and permissions. The parts that the spec says stay
    unencrypted are left unencrypted, as `_KeepUnencryptedParts` describes.
    With AES, the written bytes differ each time, since AES encryption is
    random. The content stays the same.

    Args:
        writer (PdfWriter): The writer, whose PDF isn't encrypted.
        encryption (bytes): A PDF that is encrypted the way the written PDF
            should be, such as one from `get_encryption`.
    """
    _use_encryption(writer, _read_encryption(encryption))


@lru_cache(maxsize=8)
def _read_encryption(encryption: bytes) -> PdfReader:
    """
    Opens a PDF from `get_encryption`, so its encryption can be used.

    pypdf opens it with the empty password. The result is cached using
    lru_cache, so each encryption is only parsed once.

    Args:
        encryption (bytes): The PDF.

    Returns:
        PdfReader: The PDF, as pypdf reads it.
    """
    return PdfReader(BytesIO(encryption))


def _use_encryption(writer: PdfWriter, reader: PdfReader) -> None:
    """
    Makes a writer encrypt its PDF the way a reader's PDF is encrypted.

    The writer gets the reader's encryption object, which already has the key
    that the empty password opened, a copy of its `/Encrypt` dictionary, and
    its file identifiers. The file identifiers are kept because most
    encryption keys are made from the first one. A PDF without them keeps
    having none.

    Args:
        writer (PdfWriter): The writer.
        reader (PdfReader): The encrypted PDF, opened with the empty password.
    """
    # pylint: disable=W0212
    source = cast(DictionaryObject, reader.trailer[Encrypt].get_object())
    entry = DictionaryObject(
        {key: value.clone(writer) for key, value in source.items()}
    )
    # the spec's default is true
    encrypts_metadata = source.get(EncryptMetadata) != BooleanObject(False)

    writer._add_object(entry)  # type: ignore # noqa: SLF001
    writer._encryption = _KeepUnencryptedParts(  # type: ignore # noqa: SLF001
        reader._encryption,  # type: ignore # noqa: SLF001
        encrypts_metadata,
    )
    writer._encrypt_entry = entry  # type: ignore # noqa: SLF001

    ids = reader.trailer.get(ID)
    ids = None if ids is None else ids.get_object().clone(writer)
    # the name of this attribute changed after pypdf 6.19
    name = "_file_identifiers" if hasattr(writer, "_file_identifiers") else "_ID"
    setattr(writer, name, ids)


class _KeepUnencryptedParts:
    """
    A PDF's encryption that leaves unencrypted what the spec says to.

    These parts stay unencrypted:

    - The `/Contents` of a signature dictionary. A signature dictionary is a
      dictionary with a `/ByteRange`, as qpdf finds them too.
    - The data of an XMP metadata stream, when the PDF's `/EncryptMetadata`
      is false. The stream's dictionary is still encrypted.

    pypdf encrypts every string and stream, so this wraps pypdf's encryption
    object and skips them. pypdf's writer only calls `encrypt_object`, so
    that is all this provides.
    """

    def __init__(self, encryption: Any, encrypts_metadata: bool) -> None:
        """
        Wraps pypdf's encryption object.

        Args:
            encryption (Any): pypdf's encryption object, from a `PdfReader`.
            encrypts_metadata (bool): Whether XMP metadata streams are
                encrypted, as the PDF's `/EncryptMetadata` says.
        """
        super().__init__()
        self._encryption = encryption
        self._encrypts_metadata = encrypts_metadata

    def encrypt_object(self, obj: Any, idnum: int, generation: int) -> Any:
        """
        Encrypts an object of the PDF, as pypdf's encryption object does.

        Args:
            obj (Any): The object.
            idnum (int): Its object number, which its key is made from.
            generation (int): Its generation number, which its key is made
                from too.

        Returns:
            Any: The encrypted object.
        """
        crypt_filter = self._encryption._make_crypt_filter(  # noqa: SLF001 # pylint: disable=W0212
            idnum, generation
        )
        if not self._encrypts_metadata and _is_metadata(obj):
            return _encrypt_dictionary_only(crypt_filter, obj)

        return _encrypt_object(crypt_filter, obj)


def _is_metadata(obj: Any) -> bool:
    """
    Checks whether an object is an XMP metadata stream.

    Its `/Type` is `/Metadata` and its `/Subtype` is `/XML`. Either name can
    be stored as an object of its own.

    Args:
        obj (Any): The object.

    Returns:
        bool: Whether the object is an XMP metadata stream.
    """
    return (
        isinstance(obj, StreamObject)
        and get_entry(obj, Type) == Metadata
        and get_entry(obj, Subtype) == XML
    )


def _encrypt_dictionary_only(crypt_filter: Any, stream: StreamObject) -> StreamObject:
    """
    Encrypts the dictionary of a stream, but not its data.

    This copies how pypdf encrypts a stream, but keeps the data as it is.

    Args:
        crypt_filter (Any): pypdf's cipher for the stream's object number.
        stream (StreamObject): The stream.

    Returns:
        StreamObject: The stream, with its dictionary encrypted.
    """
    result = StreamObject()
    result.update(stream)
    result.set_data(stream._data)  # type: ignore # noqa: SLF001 # pylint: disable=W0212
    for key, value in stream.items():
        result[key] = _encrypt_object(crypt_filter, value)
    return result


def _encrypt_object(crypt_filter: Any, obj: Any) -> Any:
    """
    Encrypts an object and the objects in it, except signature contents.

    Args:
        crypt_filter (Any): pypdf's cipher for the object's number.
        obj (Any): The object.

    Returns:
        Any: The encrypted object.
    """
    if isinstance(obj, DictionaryObject) and not isinstance(obj, StreamObject):
        result = DictionaryObject()
        for key, value in obj.items():
            skip = key == Contents and ByteRange in obj
            result[key] = value if skip else _encrypt_object(crypt_filter, value)
        return result
    if isinstance(obj, ArrayObject):
        return ArrayObject(_encrypt_object(crypt_filter, each) for each in obj)

    # strings and streams; pypdf returns other objects, such as numbers, as
    # they are
    return crypt_filter.encrypt_object(obj)
