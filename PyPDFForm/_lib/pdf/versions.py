"""
Read and choose PDF versions.

A PDF's header declares its version, and its catalog's `/Version` can declare
a newer one. These functions read and set both, compare versions, and find the
lowest version that the features of a PDF need, or that what a merged PDF keeps
of each of its sources needs.
"""

from collections.abc import Sequence
from typing import Any, cast

from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    NumberObject,
)

from ..backends.pypdf.adapter import get_array, get_dictionary, get_entry, read_pdf
from ..core.cache import cached
from ..core.constants import COMB, PDF_VERSIONS
from ..core.pdf_names import (
    CA,
    FT,
    TU,
    URI,
    AcroForm,
    Annots,
    Ff,
    Fields,
    Filter,
    FlateDecode,
    FontFile2,
    Info,
    JavaScript,
    OpenAction,
    Parent,
    Root,
    S,
    Sig,
    SMask,
    Subtype,
    T,
    Title,
    ToUnicode,
    Version,
    Widget,
    ca,
)
from .objects import get_form_fonts

_VERSION_IDENTIFIER_PREFIX = b"%PDF-"

_VERSION_IDENTIFIERS = [
    _VERSION_IDENTIFIER_PREFIX + version.encode() for version in PDF_VERSIONS
]

# Minimum PDF versions of the features that PyPDFForm can add, from the
# "(PDF 1.x)" marks of the PDF Reference
_FEATURE_VERSIONS_BY_KEY = {
    # an annotation's title; fields, Hide actions, and threads are 1.1 or later
    T: "1.1",
    FontFile2: "1.1",
    OpenAction: "1.1",
    AcroForm: "1.2",
    ToUnicode: "1.2",
    TU: "1.3",
    SMask: "1.4",
}
_FEATURE_VERSIONS_BY_SUBTYPE = {
    Widget: "1.2",
    "/Stamp": "1.3",
    "/Highlight": "1.3",
    "/Underline": "1.3",
    "/StrikeOut": "1.3",
    "/Squiggly": "1.4",
}
_FEATURE_VERSIONS_BY_ACTION = {URI: "1.1", JavaScript: "1.3"}
_FEATURE_VERSIONS_BY_FILTER = {FlateDecode: "1.2"}
_FEATURE_VERSIONS_BY_FIELD_TYPE = {Sig: "1.3"}
_TITLE_VERSION = "1.1"  # the title in the document information dictionary
_ALPHA_VERSION = "1.4"  # a numeric /CA or /ca, for constant opacity
_COMB_VERSION = "1.5"  # also RadiosInUnison, the same bit for radio buttons
# no feature above needs a newer version, so newer documents are never raised
_NEWEST_FEATURE_VERSION = max(
    [
        *_FEATURE_VERSIONS_BY_KEY.values(),
        *_FEATURE_VERSIONS_BY_SUBTYPE.values(),
        *_FEATURE_VERSIONS_BY_ACTION.values(),
        *_FEATURE_VERSIONS_BY_FILTER.values(),
        *_FEATURE_VERSIONS_BY_FIELD_TYPE.values(),
        _TITLE_VERSION,
        _ALPHA_VERSION,
        _COMB_VERSION,
    ],
    key=lambda version: tuple(int(part) for part in version.split(".")),
)


def get_version(pdf: bytes) -> str | None:
    """
    Extracts the PDF header version from a byte stream.

    The stream is checked against the supported PDF header identifiers defined
    in this module. The function inspects the original bytes directly so callers
    can capture a document's version before handing it to tools that may rewrite
    the header during output processing.

    Args:
        pdf (bytes): The PDF stream to inspect.

    Returns:
        str | None: The PDF version string, or None when the stream does not
            start with a known PDF version identifier.
    """

    version_identifier_length = len(_VERSION_IDENTIFIERS[0])
    version_identifier = pdf[:version_identifier_length]
    if version_identifier not in _VERSION_IDENTIFIERS:
        return None

    return version_identifier[len(_VERSION_IDENTIFIER_PREFIX) :].decode()


def set_version(pdf: bytes, old: str | None, new: str | None) -> bytes:
    """
    Replaces the first PDF header version marker in a byte stream.

    This helper only changes the literal header marker, such as `%PDF-1.7`; it
    does not validate or rewrite the document for version-specific feature
    compatibility. It is used after egress rewrites so output keeps the wrapper's
    cached version instead of inheriting a writer-selected version.

    Args:
        pdf (bytes): The PDF stream to update.
        old (str | None): The currently present PDF version string. When
            None, the header token after `%PDF-` is replaced if one exists.
        new (str | None): The PDF version string to write into the header. When
            None, the PDF stream is returned unchanged.

    Returns:
        bytes: The PDF stream with the first matching version marker replaced.
    """

    if new is None or old == new:
        return pdf

    new_header = _VERSION_IDENTIFIER_PREFIX + new.encode()

    if old is None:
        if not pdf.startswith(_VERSION_IDENTIFIER_PREFIX):
            return pdf

        header_end = len(pdf)
        for separator in (b"\r", b"\n"):
            separator_index = pdf.find(separator, len(_VERSION_IDENTIFIER_PREFIX))
            if separator_index != -1:
                header_end = min(header_end, separator_index)

        return new_header + pdf[header_end:]

    old_header = _VERSION_IDENTIFIER_PREFIX + old.encode()
    if pdf.startswith(old_header):
        return new_header + pdf[len(old_header) :]

    return pdf.replace(old_header, new_header, 1)


def version_number(version: str | None) -> tuple[int, ...] | None:
    """
    Converts a PDF version string to numbers that compare in version order.

    Args:
        version (str | None): The PDF version string, such as "1.7".

    Returns:
        tuple[int, ...] | None: The version's numbers, such as (1, 7), or None
            when the version is None or not made of numbers.
    """

    if version is None:
        return None

    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return None


def get_newest_version(versions: Sequence[str | None]) -> str | None:
    """
    Gets the newest of several PDF versions.

    Args:
        versions (Sequence[str | None]): The PDF version strings. None and
            versions that are not made of numbers are ignored.

    Returns:
        str | None: The newest version, or None when none can be compared.
    """

    return max(
        (version for version in versions if version_number(version) is not None),
        key=lambda version: version_number(version) or (),
        default=None,
    )


def get_older_version(version: str | None, other: str | None) -> str | None:
    """
    Gets the older of two PDF versions.

    Args:
        version (str | None): A version, or None when nothing needs one.
        other (str | None): Another version, or None when nothing needs one.

    Returns:
        str | None: The older version, or None when either is None, since
            then nothing needs a version.
    """
    if version is None or other is None:
        return None
    return other if get_newest_version([version, other]) == version else version


# entries whose name value is looked up in a feature table
_FEATURE_VERSIONS_BY_NAME = {
    Subtype: _FEATURE_VERSIONS_BY_SUBTYPE,
    S: _FEATURE_VERSIONS_BY_ACTION,
    FT: _FEATURE_VERSIONS_BY_FIELD_TYPE,
    Filter: _FEATURE_VERSIONS_BY_FILTER,
}
# every key that `_get_feature_version` can find a feature in
_FEATURE_KEYS = frozenset(
    [*_FEATURE_VERSIONS_BY_KEY, *_FEATURE_VERSIONS_BY_NAME, Ff, CA, ca]
)


def _get_feature_version(key: str, value: Any) -> str | None:
    """
    Gets the minimum PDF version of a dictionary entry that PyPDFForm can add.

    The entry is checked against the feature tables in this module: entries
    such as `/AcroForm` by key, annotations by `/Subtype`, actions by `/S`,
    signature fields by `/FT`, compressed streams by `/Filter`, comb text
    fields and radio buttons in unison by their `/Ff` bit, and constant
    opacity by a numeric `/CA` or `/ca`, which tells it from the caption of a
    widget's `/MK`.

    Args:
        key (str): The entry's key.
        value (Any): The entry's value, with indirect references resolved.

    Returns:
        str | None: The minimum PDF version of the feature, or None when the
            entry is not in the feature tables.
    """

    if key in _FEATURE_VERSIONS_BY_KEY:
        return _FEATURE_VERSIONS_BY_KEY[key]

    if key == Ff and isinstance(value, NumberObject) and value & COMB:
        return _COMB_VERSION

    if key in (CA, ca) and isinstance(value, (NumberObject, FloatObject)):
        return _ALPHA_VERSION

    table = _FEATURE_VERSIONS_BY_NAME.get(key, {})
    names = [
        each.get_object()
        for each in (value if isinstance(value, ArrayObject) else [value])
    ]  # a /Filter can be an array of filters
    return get_newest_version(
        [
            table[name]
            for name in names
            if isinstance(name, NameObject) and name in table
        ]
    )


@cached
def get_required_version(pdf: bytes) -> str | None:
    """
    Gets the lowest PDF version that supports the features PyPDFForm can add.

    Every object reachable from the trailer is checked against the feature
    tables in this module, such as interactive forms (1.2), JavaScript actions
    (1.3), and comb text fields (1.5), and so is the title in the document
    information dictionary (1.1). Features that PyPDFForm doesn't add are not
    checked. The result can be reused while caching is enabled.

    Args:
        pdf (bytes): The PDF stream to inspect.

    Returns:
        str | None: The highest minimum version among the features found, or
            None when the stream has none of them or cannot be read.
    """

    if not pdf:
        return None

    try:
        reader = read_pdf(pdf)
        info = get_dictionary(reader.trailer, Info)
        title = _TITLE_VERSION if info is not None and Title in info else None
        return get_newest_version([title, _get_features_version([reader.trailer])])
    except PyPdfError:
        return None


def _merged_version_boundaries(reader: PdfReader) -> list[IndirectObject]:
    """Collect references a page scan must skip to avoid counting other inputs."""
    stop = [cast("IndirectObject", reader.trailer.raw_get(Root))]
    for owner, key in ((reader.root_object, AcroForm), (reader.trailer, Info)):
        value = owner.get(key)
        if isinstance(value, IndirectObject):
            stop.append(value)
    for page in reader.pages:
        stop.append(cast("IndirectObject", page.indirect_reference))
        parent = page.get(Parent)
        while isinstance(parent, IndirectObject) and parent not in stop:
            stop.append(parent)
            parent = cast("DictionaryObject", parent.get_object()).get(Parent)

    return stop


def get_kept_versions(
    merged: bytes, sources: Sequence[bytes], with_form: bool = False
) -> list[str | None]:
    """
    Gets the lowest PDF version for what a merged PDF keeps of each source.

    The merged PDF has each source's pages in order. What it keeps of a
    source is what that source's pages lead to in the merged PDF. So the scan
    starts at those pages and never follows a page's `/Parent`, other pages,
    or the parts that belong to the whole merged PDF: its catalog, its form,
    and its document info. References to the new catalog therefore do not
    count features belonging to other inputs.

    The rest is counted from the sources themselves:

    - Form fonts and fields, including roots without page widgets. Skip the
      source catalog, pages and annotations already counted in their final
      form above. The form itself requires 1.2.
    - The first source's title, which the merged PDF keeps.
    - The form, for the first source, with `with_form`.

    Args:
        merged (bytes): The merged PDF, made from `sources` in order.
        sources (Sequence[bytes]): The PDFs that were merged.
        with_form (bool): Whether the merged PDF gets a form anyway, such as
            the one that the first source's `need_appearances` setting adds.
            Defaults to False.

    Returns:
        list[str | None]: For each source, the highest minimum version
            among the features found, or None when there are none.
    """
    reader = read_pdf(merged)
    stop = _merged_version_boundaries(reader)
    result = []
    offset = 0
    for i, source in enumerate(sources):
        source_reader = read_pdf(source)
        count = len(source_reader.pages)
        pages = [
            DictionaryObject(
                {key: value for key, value in page.items() if key != Parent}
            )
            for page in reader.pages[offset : offset + count]
        ]
        offset += count

        fonts = get_form_fonts(source_reader.root_object)
        form = get_dictionary(source_reader.root_object, AcroForm)
        fields = get_array(form, Fields) if form is not None else []
        source_stop = [source_reader.trailer.raw_get(Root)]
        for page in source_reader.pages:
            source_stop.append(page.indirect_reference)
            source_stop.extend(
                ref
                for ref in get_array(page, Annots)
                if isinstance(ref, IndirectObject)
            )
        versions = [
            _get_features_version(pages, skip=stop),
            _get_features_version([*fonts.values(), *fields], skip=source_stop),
        ]
        if fonts or fields or (i == 0 and with_form):
            versions.append(_FEATURE_VERSIONS_BY_KEY[AcroForm])
        info = get_dictionary(source_reader.trailer, Info)
        if i == 0 and info is not None and Title in info:
            versions.append(_TITLE_VERSION)
        result.append(get_newest_version(versions))

    return result


def _get_features_version(
    start: list, skip: Sequence[IndirectObject] = ()
) -> str | None:
    """
    Gets the lowest PDF version for the features reachable from some objects.

    Every object reachable from `start` is checked against the feature tables
    in this module, as `_get_feature_version` describes.

    Args:
        start (list): The objects to start from, such as a trailer.
        skip (Sequence[IndirectObject]): References not to follow. Defaults
            to none.

    Returns:
        str | None: The highest minimum version among the features found, or
            None when there are none.
    """
    result = None
    seen = {(each.idnum, each.generation) for each in skip}
    stack = list(start)
    while stack:
        obj = stack.pop()
        if isinstance(obj, IndirectObject):
            if (obj.idnum, obj.generation) in seen:
                continue
            seen.add((obj.idnum, obj.generation))
            obj = obj.get_object()

        if isinstance(obj, ArrayObject):
            stack.extend(obj)
        elif isinstance(obj, DictionaryObject):
            result = _read_dictionary_features(obj, stack, result)
    return result


def _read_dictionary_features(
    obj: DictionaryObject, stack: list, result: str | None
) -> str | None:
    """
    Reads the features of a dictionary's entries, and follows its values.

    Args:
        obj (DictionaryObject): The dictionary.
        stack (list): The objects left to check, which its values are added to.
        result (str | None): The highest minimum version found so far.

    Returns:
        str | None: The highest minimum version, with the dictionary's
            features.
    """
    for key, value in obj.items():
        stack.append(value)
        if key not in _FEATURE_KEYS:
            continue
        result = get_newest_version(
            [result, _get_feature_version(key, value.get_object())]
        )
    return result


def get_output_version(
    version: str | None, baseline: str | None, required: str | None
) -> str | None:
    """
    Chooses the PDF header version to write for a document.

    The document's version, read from its template or set by
    `PdfWrapper.change_version`, is kept unless the document needs a newer
    one for a feature that was added since: that is, unless the version it
    requires is newer than both its version and the baseline, the version its
    own content required then. A document whose header already understates
    its own content keeps that header.

    Args:
        version (str | None): The document's version.
        baseline (str | None): The version that the document's content
            required when its version was read or set.
        required (str | None): The version that the document's current
            content requires, from `get_required_version`.

    Returns:
        str | None: `required` when it is newer than both `version` and
            `baseline`, otherwise `version`.
    """

    covered = get_newest_version([version, baseline])
    if get_newest_version([covered, required]) == covered:
        return version

    return required


@cached
def get_catalog_version(pdf: bytes) -> str | None:
    """
    Gets the PDF version that the document catalog's `/Version` entry declares.

    A catalog `/Version` overrides the header's version when it is newer. It
    is lost when only some pages are copied into a new document, so their
    version has to come from the header and this entry together. The result
    can be reused while caching is enabled.

    Args:
        pdf (bytes): The PDF stream to inspect.

    Returns:
        str | None: The declared version, or None when the catalog has no
            `/Version` with a supported version, or the stream cannot be read.
    """

    if not pdf:
        return None

    try:
        reader = read_pdf(pdf)
    except PyPdfError:
        return None
    return read_catalog_version(reader)


def read_catalog_version(reader: PdfReader) -> str | None:
    """
    Gets the version that the catalog of a PDF that is already read declares.

    Args:
        reader (PdfReader): The PDF.

    Returns:
        str | None: The declared version, as `get_catalog_version` reads it,
            or None when the catalog can't be read.
    """

    try:
        return read_version_entry(reader)
    except PyPdfError:
        return None


def read_version_entry(reader: PdfReader) -> str | None:
    """
    Reads the PDF version that a document catalog's `/Version` declares.

    Args:
        reader (PdfReader): The PDF.

    Returns:
        str | None: The declared version, or None when the catalog has no
            `/Version` with a supported version.
    """
    value = get_entry(reader.root_object, Version)
    if isinstance(value, NameObject) and value[1:] in PDF_VERSIONS:
        return value[1:]

    return None


def can_need_newer_version(version: str | None) -> bool:
    """
    Checks whether a feature that PyPDFForm can add may need a newer version.

    No feature in the feature tables needs a version newer than
    `_NEWEST_FEATURE_VERSION`, so a document at that version or newer is never
    raised, and scanning it with `get_required_version` can be skipped.

    Args:
        version (str | None): The document's version.

    Returns:
        bool: False when `version` is at least `_NEWEST_FEATURE_VERSION`,
            otherwise True, including when the version is unknown.
    """

    number = version_number(version)
    return number is None or number < (version_number(_NEWEST_FEATURE_VERSION) or ())
