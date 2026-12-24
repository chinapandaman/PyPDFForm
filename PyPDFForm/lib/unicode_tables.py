# -*- coding: utf-8 -*-
"""
Load fontTools' tables of glyph names, encodings and scripts on first use.

Only generated appearances use them, to read and draw text, so importing
PyPDFForm doesn't load `fontTools.agl`, `fontTools.encodings` or
`fontTools.unicodedata`. Get these tables from this module rather than
importing those modules at the top of another one.
"""

from functools import lru_cache
from typing import Mapping


def glyph_names() -> Mapping[int, str]:
    """
    Gives the glyph names of Adobe's glyph list.

    Returns:
        Mapping[int, str]: The glyph name of each code point that has one.
    """
    from fontTools.agl import UV2AGL  # pylint: disable=import-outside-toplevel

    return UV2AGL


def glyph_character(name: str) -> str:
    """
    Gives the characters of a glyph name.

    fontTools reads the name as Adobe's glyph list does, which also decodes
    names such as `uni0E01`, `u1F600` and `f_i`.

    Args:
        name (str): The glyph name, without the leading `/`.

    Returns:
        str: The characters, or an empty string for a name that isn't known,
            such as `.notdef`.
    """
    from fontTools.agl import toUnicode  # pylint: disable=import-outside-toplevel

    return toUnicode(name)


@lru_cache(maxsize=None)
def standard_encoding() -> tuple[str, ...]:
    """
    Gives the characters of the standard encoding.

    Returns:
        tuple[str, ...]: The character of each code from 0 to 255, empty for
            a code the encoding doesn't define.
    """
    from fontTools.encodings.StandardEncoding import StandardEncoding  # pylint: disable=import-outside-toplevel

    return tuple(glyph_character(name) for name in StandardEncoding)


def unicode_scripts(text: str) -> set[str]:
    """
    Gives the Unicode scripts of a text's characters.

    Args:
        text (str): The text.

    Returns:
        set[str]: The ISO 15924 code of each character's script, such as
            `Latn`.
    """
    from fontTools.unicodedata import script  # pylint: disable=import-outside-toplevel

    return {script(character) for character in text}
