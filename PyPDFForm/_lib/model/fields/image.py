"""
The `ImageField` class, which describes an image field to create. It inherits
the signature field's sizing properties.
"""

from dataclasses import dataclass

from ..widgets.image import Image
from .signature import SignatureField


@dataclass
class ImageField(SignatureField):
    """
    Represents an image field in a PDF document.

    This dataclass extends `SignatureField`, whose optional width and height
    values it inherits; when omitted, they are 160 and 90 points. It is
    created by `ImageWidget`.
    """

    MIDDLEWARE = Image
