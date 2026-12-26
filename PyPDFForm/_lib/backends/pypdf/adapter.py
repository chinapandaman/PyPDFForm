"""Resolve and compare PDF objects and serialize writers with pypdf."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from typing import Any, cast

from pypdf import PdfReader, PdfWriter
from pypdf.errors import ParseError, PdfReadError, PyPdfError
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    PdfObject,
    StreamObject,
)

from ...core.errors import (
    OutputError,
    PyPDFFormError,
    UnsupportedFeatureError,
    translate,
)
from ...core.pdf_names import Length, Resources, XObject


@contextmanager
def reading_pdf() -> Iterator[None]:
    """Include lazy object resolution in the input error boundary."""
    try:
        yield
    except (PdfReadError, ParseError) as error:
        # A lazy read can call another adapter, including a writer.
        if isinstance(error, PyPDFFormError):
            raise
        raise translate(
            UnsupportedFeatureError, error, f"Cannot read PDF: {error}"
        ) from error


@reading_pdf()
def read_pdf(data: bytes) -> PdfReader:
    """Open immutable input with a fresh buffer for lazy object reads."""
    return PdfReader(BytesIO(data))


def new_pdf() -> PdfWriter:
    """Create an empty PDF to build or copy into."""
    return PdfWriter()


@reading_pdf()
def edit_pdf(data: bytes) -> PdfWriter:
    """Clone a complete PDF into a new writer."""
    return PdfWriter(BytesIO(data))


@reading_pdf()
def field_writer(stream: bytes) -> PdfWriter:
    """Clone a form and release the source reader before building the writer graph."""
    if not stream:
        return PdfWriter()
    with BytesIO(stream) as source, PdfReader(source) as reader:
        writer = PdfWriter(clone_from=reader)
        writer.reset_translation()
        return writer


@reading_pdf()
def clone_drawn_xobject(writer: PdfWriter, drawing: bytes) -> IndirectObject:
    """
    Clones the XObject that a disposable drawing paints into a writer.

    The drawing is a one-page PDF, such as `backends.reportlab.drawing.draw_page`
    makes for one image, whose page paints a single XObject. The copy
    includes the objects it refers to, such as an image's soft mask, and
    stays valid once the drawing is closed. The writer then forgets which
    objects it cloned from the drawing's reader, since a later reader can
    have the same identity and would otherwise get those copies.

    Args:
        writer (PdfWriter): The writer that owns the copy.
        drawing (bytes): The drawing.

    Returns:
        IndirectObject: The writer-owned reference to the copy.
    """
    with BytesIO(drawing) as source, PdfReader(source) as reader:
        resources = cast("DictionaryObject", get_dictionary(reader.pages[0], Resources))
        xobjects = cast("DictionaryObject", get_dictionary(resources, XObject))
        original = cast("IndirectObject", xobjects.raw_get(next(iter(xobjects))))
        copy = original.clone(writer)
        writer.reset_translation(reader)
        return copy


def stored_bytes(stream: StreamObject) -> bytes:
    """Read the original encoded payload without decompressing the stream."""
    return stream._data  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001 # pylint: disable=W0212


def add_object(writer: PdfWriter, obj: PdfObject) -> IndirectObject:
    """Register a destination object and return its writer-owned reference."""
    return writer._add_object(obj)  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001 # pylint: disable=W0212


def write_pdf(writer: PdfWriter) -> bytes:
    """Serialize a writer into an independent byte string."""
    with BytesIO() as buffer:
        try:
            writer.write(buffer)
        except PyPdfError as error:
            raise translate(OutputError, error, f"Cannot write PDF: {error}") from error
        return buffer.getvalue()


def get_array(obj: DictionaryObject, key: str) -> ArrayObject:
    """
    Gets an array entry of a dictionary, resolving indirect references.

    A missing entry reads as an empty array, and so does a null, which ISO
    32000-1 treats as an absent entry, or any other value that is not an array.
    Such an empty array is not stored in `obj`, so changing it has no effect.

    Args:
        obj (DictionaryObject): The dictionary to read.
        key (str): The entry's key.

    Returns:
        ArrayObject: The resolved array, or a new empty array.
    """
    value = obj.get(key)
    value = value.get_object() if value is not None else None
    return value if isinstance(value, ArrayObject) else ArrayObject()


def get_dictionary(obj: Mapping[str, PdfObject], key: str) -> DictionaryObject | None:
    """
    Gets a dictionary entry of a dictionary, resolving indirect references.

    Args:
        obj (Mapping[str, PdfObject]): The dictionary to read.
        key (str): The entry's key.

    Returns:
        DictionaryObject | None: The resolved dictionary, or None when the
            entry is missing, null, or not a dictionary.
    """
    value = obj.get(key)
    value = value.get_object() if value is not None else None
    return value if isinstance(value, DictionaryObject) else None


def get_entry(obj: Mapping[str, PdfObject], key: str) -> object:
    """
    Gets an entry of a dictionary, resolving an indirect reference.

    Args:
        obj (Mapping[str, PdfObject]): The dictionary to read.
        key (str): The entry's key.

    Returns:
        object: The resolved value, or None when the entry is missing or null,
            which ISO 32000-1 treats as absent.
    """
    value = obj.get(key)
    value = value.get_object() if value is not None else None
    return None if isinstance(value, NullObject) else value


def get_name(obj: DictionaryObject, key: str) -> NameObject | None:
    """
    Gets a name entry of a dictionary, resolving an indirect reference.

    Use it for an entry that is compared with names or looked up by them,
    such as an action's `/S`. An entry that is another type, as some
    structure attributes have under `/S`, reads as no name.

    Args:
        obj (DictionaryObject): The dictionary to read.
        key (str): The entry's key.

    Returns:
        NameObject | None: The resolved name, or None when the entry is
            missing, null, or not a name.
    """
    value = get_entry(obj, key)
    return value if isinstance(value, NameObject) else None


def get_content_digest(obj: PdfObject) -> bytes:
    """
    Gets a digest of an object's content, to compare objects of different PDFs.

    References are followed, so the digest doesn't depend on object numbers,
    and a reference to an object already reached stands for that object, so a
    cycle ends. Streams are compared by their stored bytes, so the same data
    compressed in two ways has two digests.

    Args:
        obj (PdfObject): The object, or a reference to it.

    Returns:
        bytes: The digest.
    """
    digest = sha256()
    seen: dict[int, int] = {}
    pending: list[Any] = [obj]
    while pending:
        value = pending.pop()
        if isinstance(value, IndirectObject):
            if value.idnum in seen:
                digest.update(f"reference {seen[value.idnum]};".encode())
                continue
            seen[value.idnum] = len(seen)
            value = value.get_object()

        description: Any
        children: list[Any] = []
        if isinstance(value, StreamObject):
            # its length is the length of its stored bytes
            keys = sorted(key for key in value if key != Length)
            data = stored_bytes(value)
            description = ("stream", keys, sha256(data).digest())
            children = [value.raw_get(key) for key in keys]
        elif isinstance(value, DictionaryObject):
            keys = sorted(value)
            description = ("dictionary", keys)
            children = [value.raw_get(key) for key in keys]
        elif isinstance(value, ArrayObject):
            description = ("array", len(value))
            children = list(value)
        else:
            description = (type(value).__name__, value)
        digest.update(f"{description!r};".encode("utf-8", "backslashreplace"))
        pending.extend(reversed(children))

    return digest.digest()
