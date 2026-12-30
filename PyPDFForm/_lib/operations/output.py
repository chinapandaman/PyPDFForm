"""
Prepare PDF output and publish serialized PDFs to filesystem paths.

Before `PdfWrapper.read()` returns the final bytes, `sync_acroform_fields`
adds the fields of page widget annotations to the AcroForm `/Fields` array and
makes widget appearances valid. `appearance_streams_handler`, in the
appearance layer, handles the appearance streams and the /NeedAppearances
flag.

For path output, `write_path()` writes serialized bytes to a sibling temporary
file and closes it before atomic replacement. It follows symlinks, preserves
existing permission bits, and cleans up failed temporary writes. A path that
can't name a file, such as one with a null character, raises
`UnusablePathError` before anything is written.
"""

import os
import stat
from contextlib import suppress
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, cast

from pypdf import PdfWriter
from pypdf.generic import ArrayObject

from ..appearance.repair import repair_appearance, repair_checkbox_state
from ..backends.pypdf.adapter import field_writer, write_pdf
from ..backends.pypdf.encryption import use_encryption
from ..core.errors import OutputOSError, UnusablePathError
from ..core.pdf_names import AP, AS
from ..pdf.catalog_fields import FieldKey, list_catalog_fields, list_field
from ..pdf.fields.graph import FieldGraph
from ..pdf.fields.inline import share_inline_objects

if TYPE_CHECKING:
    from pypdf.generic import IndirectObject


def write_path(dest: str | bytes | os.PathLike, content: bytes) -> None:
    """
    Write serialized content to a sibling temporary file and replace its target.

    Symlinks are followed. Existing permission bits are copied before replacement;
    new files retain the temporary file's private permissions. Other file metadata
    and hard-link relationships are not preserved. Failures before replacement
    leave the destination's bytes unchanged and remove the temporary file.
    A path-like `dest` gives its path with `os.fspath` first, so an error its
    `__fspath__` raises is left as it is.

    Args:
        dest (str | bytes | os.PathLike): The path to write to.
        content (bytes): The bytes to write.

    Raises:
        UnusablePathError: If `dest` can't name a file, such as a path with a
            null character, as `UnusablePathError` describes. Nothing is
            written. It is also a `ValueError`.
        OSError: If writing fails, such as `PermissionError` or
            `FileNotFoundError` for a directory that doesn't exist, or an
            `OutputError` if `dest` isn't a regular file or the temporary
            file was written incompletely.
    """
    path, destination_stat = _find_destination(os.fspath(dest))
    mode = None
    if destination_stat is not None:
        if not stat.S_ISREG(destination_stat.st_mode):
            message = "The output destination must be a regular file."
            raise OutputOSError(message)
        mode = stat.S_IMODE(destination_stat.st_mode)

    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="wb", prefix=".pypdfform-", dir=os.path.dirname(path), delete=False
        ) as output:
            temporary_path = output.name
            if output.write(content) != len(content):
                message = "The temporary PDF write was incomplete."
                raise OutputOSError(message)

        if mode is not None:
            os.chmod(temporary_path, mode)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                try:
                    os.unlink(temporary_path)
                except PermissionError:
                    # Windows cannot unlink a temporary file made read-only above.
                    os.chmod(temporary_path, stat.S_IRUSR | stat.S_IWUSR)
                    os.unlink(temporary_path)


def _find_destination(path: str | bytes) -> tuple[str, os.stat_result | None]:
    """
    Follows the symlinks of a destination path and reads what it names.

    Args:
        path (str | bytes): The path, as `os.fspath` gives it.

    Returns:
        tuple[str, os.stat_result | None]: The path with its symlinks
            followed, and the status of what it names, or None when nothing
            is there.

    Raises:
        UnusablePathError: If the path can't name a file, such as one with a
            null character, as `UnusablePathError` describes. It is also a
            `ValueError`.
        OSError: If the status can't be read, such as `PermissionError`.
    """
    try:
        # on POSIX os.path.realpath raises the ValueError for such a path; on
        # Windows, where it gives the path back, os.stat does, or os.fsdecode
        # for bytes that aren't UTF-8
        real_path = os.path.realpath(os.fsdecode(path))
        try:
            return real_path, os.stat(real_path)
        except FileNotFoundError:
            return real_path, None
    except ValueError as error:
        raise UnusablePathError(str(error)) from error


def sync_acroform_fields(
    pdf: bytes, encryption: bytes | None = None, keep_unchanged: bool = False
) -> bytes:
    """
    Adds the fields of page widget annotations to the AcroForm `/Fields` array.

    Operations such as creating fields, merging, and splitting pages add cloned
    widget annotations to pages without listing their fields in the catalog.
    This function lists the top-level field of every widget annotation on a
    page, in page order, followed by every other entry the `/Fields` array
    already had, in their original order. Entries are never removed, so fields
    without a widget on a page, such as hidden fields or fields of widget types
    PyPDFForm does not support, are preserved. Removing fields is left to
    explicit operations such as `remove_widgets_by_keys`. Page widgets and
    parents stored inline are first shared with the field tree by
    `share_inline_objects`, which `PdfWrapper` already applies when it loads a
    PDF. An AcroForm dictionary is created when necessary, and null entries
    are treated as absent. The appearance (`/AP`) of every page widget is
    made valid, as `repair_appearance` describes, such as by removing the
    value string that earlier versions of PyPDFForm wrote. A checkbox left
    without an appearance gets its state from its own value, as
    `repair_checkbox_state` describes. When no page has
    a widget annotation, the original PDF stream is returned unchanged to
    avoid an unnecessary rewrite.

    With `encryption`, the PDF is written encrypted that way, as
    `use_encryption` describes, also when no page has a widget annotation,
    unless `keep_unchanged` is True. Encrypting in this write, which
    `PdfWrapper.read()` does anyway, saves reading the whole output back in
    to encrypt it.

    Args:
        pdf (bytes): The PDF stream whose AcroForm fields should be updated.
            It isn't encrypted.
        encryption (bytes | None): The encryption to write the PDF with,
            from `get_encryption`, or None to write it without encryption.
            Defaults to None.
        keep_unchanged (bool): Whether to return `pdf` as it is when no page
            has a widget annotation, even with `encryption`. `PdfWrapper.read()`
            uses this for an encrypted template that nothing changed, which
            keeps its original bytes. Defaults to False.

    Returns:
        bytes: The PDF stream with an updated AcroForm `/Fields` array, or the
            original stream when no page has a widget annotation and there is
            no encryption, or `keep_unchanged` is True.
    """
    writer = field_writer(pdf)
    if not sync_writer_fields(writer) and (encryption is None or keep_unchanged):
        return pdf

    if encryption is not None:
        use_encryption(writer, encryption)
    return write_pdf(writer)


def sync_writer_fields(writer: PdfWriter) -> bool:
    """
    Lists the fields of a writer's page widgets and repairs the widgets.

    This is what `sync_acroform_fields` does before it writes the PDF:
    inline objects are shared, the widgets' appearances repaired and the
    top-level fields listed in the AcroForm `/Fields` array, followed by
    the other entries it had. An operation that writes the PDF itself, such
    as signing it, calls this to write it once.

    Args:
        writer (PdfWriter): The writer, which is changed in place.

    Returns:
        bool: Whether a page has a widget annotation. Without one, nothing
            is changed.
    """
    share_inline_objects(writer)
    fields = ArrayObject([])
    seen_fields: set[FieldKey] = set()
    _repair_page_widgets(writer, fields, seen_fields)
    if seen_fields:
        list_catalog_fields(writer.root_object, fields, seen_fields)
    return bool(seen_fields)


def _repair_page_widgets(
    writer: PdfWriter, fields: ArrayObject, seen_fields: set[FieldKey]
) -> None:
    """
    Repairs the page widgets of a writer and lists their top-level fields.

    Args:
        writer (PdfWriter): The writer, with inline references shared.
        fields (ArrayObject): The fields listed so far, extended in place.
        seen_fields (set[FieldKey]): The keys of the listed fields, extended
            in place.
    """
    graph = FieldGraph.discover(writer)
    for occurrence in graph.widgets:
        widget = occurrence.widget.obj
        repair_appearance(writer, widget)
        if AP not in widget and AS in widget:
            repair_checkbox_state(widget)
        # Inline references were shared above. In a cycle the first
        # repeated field remains the catalog entry, as on earlier writes.
        last = graph.last_in_lineage(occurrence.widget)
        field = last if last.parent is None else graph.nodes[last.parent]
        list_field(
            cast("IndirectObject", field.obj.indirect_reference), fields, seen_fields
        )
