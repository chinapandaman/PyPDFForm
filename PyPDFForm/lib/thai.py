# -*- coding: utf-8 -*-
"""Thai line breaks and contextual glyphs for generated field appearances."""

import re
from collections.abc import Iterator

_UPPER = "\u0e31\u0e34\u0e35\u0e36\u0e37\u0e47\u0e4d"
_LOWER = "\u0e38\u0e39"
_MARKS = "\u0e48\u0e49\u0e4a\u0e4b\u0e4c"
_ABOVE = _UPPER + _MARKS + "\u0e4e"
_SARA_AM = "\u0e33"

# Sara am has an advance but its circle sits on the preceding consonant.
WRAP_UNIT = re.compile(r".[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]*\u0e33?")


def glyphs(text: str) -> Iterator[tuple[str, str]]:
    """Yield a lookup key and optional Noto Sans Thai suffix per character.

    Prefix a variant with the character that selects it. The last character
    remains the one to extract and the fallback when the variant is absent.
    """
    for i in range(len(text)):
        previous = text[i - 1] if i else "\0"
        following = text[i + 1] if i + 1 < len(text) else "\0"
        yield _glyph(text, i, previous, following)


def _glyph(text: str, i: int, previous: str, following: str) -> tuple[str, str]:
    """Give the lookup key and suffix of one character, as `glyphs` describes.

    Args:
        text (str): The text.
        i (int): The index of the character.
        previous (str): The character before it, or NUL at the start.
        following (str): The character after it, or NUL at the end.

    Returns:
        tuple[str, str]: The lookup key and the suffix, empty for none.
    """
    char = text[i]
    if char in "ญฐ" and following in _LOWER:
        return following + char, ".less"
    if char == "ฬ" and following in _ABOVE:
        return following + char, ".short"
    if "\u0e48" <= char <= "\u0e4b" and following == _SARA_AM:
        return following + char, ".small"
    if char in _MARKS and previous in _UPPER:
        return previous + char, ".small"
    if char in _UPPER or char in _MARKS:
        return _narrow_glyph(text, i, previous)
    return char, ""


def _narrow_glyph(text: str, i: int, previous: str) -> tuple[str, str]:
    """Give the narrow variant of an upper vowel or tone mark, if its consonant needs one.

    Args:
        text (str): The text.
        i (int): The index of the vowel or mark.
        previous (str): The character before it, or NUL at the start.

    Returns:
        tuple[str, str]: The lookup key and `.narrow` after a consonant with a
            tall ascender, skipping a lower vowel, or else the character
            without a suffix.
    """
    char = text[i]
    base = text[i - 2] if i >= 2 and previous in _LOWER else previous
    return (base + char, ".narrow") if base in "ปฝฟ" else (char, "")
