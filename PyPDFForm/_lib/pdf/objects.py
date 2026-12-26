"""
Read PDF objects the same way everywhere: appearance dictionaries, the names of
fields, the AcroForm's fonts, patterns of entries, and the number of pages.
"""

from typing import Any, TypeGuard

from pypdf.generic import DictionaryObject, PdfObject, StreamObject

from ..backends.pypdf.adapter import get_dictionary, get_entry, read_pdf
from ..core.pdf_names import DR, AcroForm, Font, T


def is_appearance_dictionary(obj: object) -> TypeGuard[DictionaryObject]:
    """
    Checks whether an object is a dictionary and not a stream.

    An appearance dictionary (`/AP`) and its entries of states, such as the
    normal appearance (`/N`) of a checkbox, must be dictionaries, which
    pypdf's streams are too.

    Args:
        obj (object): The resolved object.

    Returns:
        TypeGuard[DictionaryObject]: True for a dictionary, and False for a
            stream or any other object.
    """
    return isinstance(obj, DictionaryObject) and not isinstance(obj, StreamObject)


def has_name(obj: DictionaryObject) -> bool:
    """
    Checks whether a field or widget dictionary has a name (`/T`).

    A null name is absent, as ISO 32000-1 specifies for null entries, so a
    widget whose `/T` is null belongs to its parent field like a widget
    without one.

    Args:
        obj (DictionaryObject): The field or widget dictionary.

    Returns:
        bool: True if the dictionary has a `/T` that isn't null.
    """
    return get_entry(obj, T) is not None


def get_page_count(pdf: bytes) -> int:
    """
    Counts the pages of a PDF.

    Args:
        pdf (bytes): The PDF as a bytes stream, or empty bytes for no PDF.

    Returns:
        int: The number of pages, 0 for empty bytes.
    """
    return len(read_pdf(pdf).pages) if pdf else 0


def get_form_font_dictionary(catalog: DictionaryObject) -> DictionaryObject | None:
    """
    Gets the dictionary of a PDF's AcroForm fonts, its `/DR` `/Font`.

    Its entries are left as they are, so a font that is a reference isn't read.

    Args:
        catalog (DictionaryObject): The PDF's catalog, or the working copy of
            one, as `SourceCopies` gives it.

    Returns:
        DictionaryObject | None: The dictionary, or None when the PDF has
            none.
    """
    fonts: DictionaryObject | None = catalog
    for key in (AcroForm, DR, Font):
        fonts = get_dictionary(fonts, key) if fonts is not None else None
    return fonts


def get_form_fonts(catalog: DictionaryObject) -> dict[str, PdfObject]:
    """
    Gets the font resources of a PDF's AcroForm, its `/DR` fonts.

    Args:
        catalog (DictionaryObject): The PDF's catalog, or the working copy of
            one, as `SourceCopies` gives it, whose fonts are then working
            copies too.

    Returns:
        dict[str, PdfObject]: Each font dictionary, or the reference to it, by
            its name, such as `/F1`. An entry that isn't a dictionary is left
            out.
    """
    fonts = get_form_font_dictionary(catalog)
    if fonts is None:
        return {}

    return {
        name: fonts.raw_get(name)
        for name in fonts
        if get_dictionary(fonts, name) is not None
    }


def _is_value_match(pattern_value: Any, widget_value: Any) -> bool:
    """
    Checks if a widget value matches a pattern value.

    Nested dictionaries delegate to `find_pattern_match`. Other values match
    when they are equal.

    Args:
        pattern_value (Any): The value from the pattern.
        widget_value (Any): The value from the widget.

    Returns:
        bool: True if it matches, False otherwise.
    """
    if isinstance(pattern_value, dict) and isinstance(
        widget_value, (dict, DictionaryObject)
    ):
        return find_pattern_match(pattern_value, widget_value)

    return pattern_value == widget_value


def find_pattern_match(pattern: dict, widget: dict | DictionaryObject) -> bool:
    """
    Recursively finds a pattern match within a PDF widget (annotation dictionary).

    This function searches for a specific pattern within a PDF widget's
    properties. It checks the widget's immediate keys and recursively descends
    only when the pattern value and widget value are both dictionary-like.
    A match is found as soon as any requested key/value pair matches.

    Args:
        pattern (dict): The pattern to search for, represented as a dictionary.
        widget (dict | DictionaryObject): The widget to search within, which
            can be a dictionary or a DictionaryObject.

    Returns:
        bool: True if a match is found, False otherwise.
    """
    for key, value in widget.items():
        if key in pattern and _is_value_match(pattern[key], value.get_object()):
            return True

    return False
