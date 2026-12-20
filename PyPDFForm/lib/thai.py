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
    for i, char in enumerate(text):
        previous = text[i - 1] if i else "\0"
        following = text[i + 1] if i + 1 < len(text) else "\0"
        if char in "ญฐ" and following in _LOWER:
            yield following + char, ".less"
        elif char == "ฬ" and following in _ABOVE:
            yield following + char, ".short"
        elif "\u0e48" <= char <= "\u0e4b" and following == _SARA_AM:
            yield following + char, ".small"
        elif char in _MARKS and previous in _UPPER:
            yield previous + char, ".small"
        elif char in _UPPER or char in _MARKS:
            base = text[i - 2] if i >= 2 and previous in _LOWER else previous
            yield (base + char, ".narrow") if base in "ปฝฟ" else (char, "")
        else:
            yield char, ""
