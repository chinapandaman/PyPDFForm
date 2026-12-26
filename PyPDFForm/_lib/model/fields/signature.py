"""
The `SignatureField` class, which describes a signature field to create, such
as its dimensions.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...core.constants import REQUIRED_FIELD_ARGUMENTS
from ..widgets.signature import Signature
from .base import Field


@dataclass
class SignatureField(Field):
    """
    Represents a signature field in a PDF document.

    This dataclass extends the `Field` base class and defines the specific
    dimensions that can be configured for a signature input field.

    Attributes:
        width (float | None): The width of the signature field.
        height (float | None): The height of the signature field.
    """

    MIDDLEWARE = Signature
    ARGUMENT_RULES = {
        **Field.ARGUMENT_RULES,
        **{name: Signature.PROPERTY_RULES[name] for name in ("width", "height")},
    }
    NULLABLE_ARGUMENTS = frozenset(ARGUMENT_RULES) - REQUIRED_FIELD_ARGUMENTS

    width: float | None = None
    height: float | None = None
