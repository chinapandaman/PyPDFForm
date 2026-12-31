"""Resolve and compare PDF objects and serialize writers with pypdf."""

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from typing import Any, cast

from pypdf import PdfReader, PdfWriter
from pypdf.errors import ParseError, PdfReadError, PyPdfError
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    NumberObject,
    PdfObject,
    StreamObject,
    TextStringObject,
)

from ...core.errors import (
    OutputError,
    OutputOSError,
    PyPDFFormError,
    UnsupportedFeatureError,
    translate,
)
from ...core.pdf_names import ID, Length, Prev, Resources, Size, XObject, XRefStm

# how a revision of a PDF ends: with the position of its cross-reference
# section, after `startxref`, and `%%EOF` (ISO 32000-1, 7.5.5)
_END_OF_REVISION = re.compile(rb"startxref\s+(\d+)\s+%%EOF\s*\Z")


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
def incremental_writer(data: bytes) -> PdfWriter:
    """
    Opens a PDF to append a revision to, which `write_increment` writes.

    The writer remembers each object of the PDF as it was, so it can tell
    which ones change, as `get_changed_objects` gives them.

    Args:
        data (bytes): The PDF, which isn't encrypted.

    Returns:
        PdfWriter: The writer.
    """
    return PdfWriter(BytesIO(data), incremental=True)


def get_changed_objects(writer: PdfWriter) -> list[PdfObject]:
    """
    Gives the objects of the PDF that an incremental writer opened that it changed.

    New objects aren't listed.

    Args:
        writer (PdfWriter): The writer, from `incremental_writer`.

    Returns:
        list[PdfObject]: The changed objects, the writer's own.
    """
    # pypdf numbers the PDF's objects first, and remembers each one as it was
    count = len(writer._original_hash)  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001 # pylint: disable=W0212
    return [
        cast("PdfObject", each.get_object())
        for each in writer.list_objects_in_increment()
        if each.idnum <= count
    ]


def write_increment(writer: PdfWriter, previous: bytes) -> bytes:
    """
    Writes a PDF with what an incremental writer changed appended to it.

    The PDF that the writer opened stays as it is, and an incremental update
    follows it (ISO 32000-1, 7.5.6): the objects that changed and the new
    ones, a cross-reference table of just those objects and a trailer. The
    trailer has the entries of the PDF's trailer, with a `/Size` that counts
    the new objects and a `/Prev` that gives where the PDF's
    cross-reference section starts. The second file identifier of `/ID`
    changes, since it identifies the file as it was last updated (ISO
    32000-1, 14.4), and the first stays.

    Args:
        writer (PdfWriter): The writer, from `incremental_writer`.
        previous (bytes): The PDF it opened, which ends with `startxref`,
            the position of its cross-reference section and `%%EOF`, as a
            PDF that pypdf or this function writes does.

    Returns:
        bytes: The PDF with the update.

    Raises:
        OutputError: If the PDF doesn't end as it should, or writing an
            object fails. It is also an `OSError`.
    """
    end = _END_OF_REVISION.search(previous)
    if end is None:
        msg = "Cannot write PDF: the PDF to update doesn't end with its cross-reference position."
        raise OutputOSError(msg)
    trailer = read_pdf(previous).trailer
    references = sorted(writer.list_objects_in_increment(), key=lambda each: each.idnum)
    with BytesIO() as stream:
        stream.write(previous)
        positions: list[tuple[int, int, int]] = []
        try:
            for reference in references:
                positions.append((reference.idnum, reference.generation, stream.tell()))
                stream.write(f"{reference.idnum} {reference.generation} obj\n".encode())
                cast("PdfObject", reference.get_object()).write_to_stream(stream)
                stream.write(b"\nendobj\n")
        except PyPdfError as error:
            raise translate(OutputError, error, f"Cannot write PDF: {error}") from error
        start = stream.tell()
        stream.write(_get_cross_references(positions))
        entries = DictionaryObject(
            {
                NameObject(key): trailer.raw_get(key)
                for key in trailer
                if key not in (Prev, Size, XRefStm)
            }
        )
        size = trailer.get(Size)
        entries[NameObject(Size)] = NumberObject(
            max(
                [int(size) if isinstance(size, NumberObject) else 0]
                + [idnum + 1 for idnum, _, _ in positions]
            )
        )
        entries[NameObject(Prev)] = NumberObject(int(end[1]))
        identifiers = get_array(trailer, ID)
        if len(identifiers) == 2:
            # as hexadecimal strings, as pypdf writes them; the second is a
            # digest of the bytes so far, which identify this version
            first = identifiers[0]
            entries[NameObject(ID)] = ArrayObject(
                [
                    ByteStringObject(first.original_bytes)
                    if isinstance(first, (ByteStringObject, TextStringObject))
                    else first,
                    ByteStringObject(sha256(stream.getvalue()).digest()[:16]),
                ]
            )
        stream.write(b"trailer\n")
        entries.write_to_stream(stream)
        stream.write(f"\nstartxref\n{start}\n%%EOF\n".encode())
        return stream.getvalue()


def _get_cross_references(positions: list[tuple[int, int, int]]) -> bytes:
    """
    Writes the cross-reference table of an incremental update.

    Each run of consecutive object numbers gets a subsection, and each
    object an entry of 20 bytes (ISO 32000-1, 7.5.4).

    Args:
        positions (list[tuple[int, int, int]]): The number, generation and
            position of each object, in the order of their numbers.

    Returns:
        bytes: The table, from `xref`.
    """
    sections: list[list[tuple[int, int, int]]] = []
    for each in positions:
        if sections and sections[-1][-1][0] + 1 == each[0]:
            sections[-1].append(each)
        else:
            sections.append([each])
    lines = [b"xref\n"]
    for section in sections:
        lines.append(f"{section[0][0]} {len(section)}\n".encode())
        lines.extend(
            f"{position:010d} {generation:05d} n \n".encode()
            for _, generation, position in section
        )
    return b"".join(lines)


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


def get_object_bytes(obj: PdfObject) -> bytes:
    """
    Gets the bytes a writer writes for an object, without following references.

    A reference is written as its object number and generation, and a direct
    dictionary or array with everything in it, so the bytes of an entry
    change when it, or anything direct in it, changes.

    Args:
        obj (PdfObject): The object, or a reference to it.

    Returns:
        bytes: The bytes.
    """
    with BytesIO() as stream:
        obj.write_to_stream(stream)
        return stream.getvalue()


def get_entry_bytes(obj: DictionaryObject) -> dict[str, bytes]:
    """
    Gets the bytes of each entry of a dictionary, as `get_object_bytes` does.

    Args:
        obj (DictionaryObject): The dictionary.

    Returns:
        dict[str, bytes]: The bytes of each entry's value, by its key.
    """
    return {key: get_object_bytes(obj.raw_get(key)) for key in obj}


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
