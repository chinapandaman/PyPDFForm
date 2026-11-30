# -*- coding: utf-8 -*-
"""
This module defines the class for link annotations in PyPDFForm.

It provides a structure for representing and interacting with PDF link
annotations, which allow users to click and navigate to a URI or an internal page.

Classes:
    - `LinkAnnotation`: A dataclass representing the properties of a PDF link annotation.
"""

from dataclasses import dataclass
from typing import Optional, Sequence

from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    TextStringObject,
)

from ..constants import A, Link, S
from ..errors import InvalidInputValueError
from ..middleware.rules import Integer, String
from .base import Annotation


@dataclass
class LinkAnnotation(Annotation):
    """
    A dataclass representing the properties of a PDF link annotation.

    This class extends the `Annotation` base class to specifically handle
    link annotations, including the target URI or an internal page.

    A link has exactly one of `uri` and `page`.

    Attributes:
        uri (str): The URI that the link annotation points to. Defaults to
            None.
        page (int): The 1-based page number in the same PDF that the link
            annotation points to. Defaults to None.
    """

    ARGUMENT_RULES = {
        **Annotation.ARGUMENT_RULES,
        "uri": String(),
        "page": Integer(minimum=1),
    }
    NULLABLE_ARGUMENTS = frozenset({"uri", "page"})
    PAGE_ARGUMENTS = Annotation.PAGE_ARGUMENTS | {"page"}
    # check_combination: exactly one of uri and page
    SCHEMA_CONDITIONS = (
        {
            "oneOf": [
                {"properties": {"uri": {"type": "string"}}, "required": ["uri"]},
                {"properties": {"page": {"type": "integer"}}, "required": ["page"]},
            ]
        },
    )

    _annotation_type: str = Link

    uri: Optional[str] = None
    page: Optional[int] = None

    def get_specific_properties(self) -> dict:
        """
        Gets properties specific to the link annotation.

        This method extends the base properties with a URI action. A link to
        an internal page needs the pages of the target PDF, so its destination
        is built separately by `get_destination`.

        Returns:
            dict: A dictionary of PDF properties specific to the link annotation.
        """
        result = super().get_specific_properties()
        if self.uri is not None:
            result[NameObject(A)] = DictionaryObject(
                {
                    NameObject(S): NameObject("/URI"),
                    NameObject("/URI"): TextStringObject(self.uri),
                }
            )

        return result

    def get_destination(
        self, page_references: Sequence[IndirectObject]
    ) -> Optional[ArrayObject]:
        """
        Gets the destination of a link to an internal page.

        A destination in the same PDF must refer to the target page object
        rather than a page index, which is reserved for destinations in other
        PDFs. The 1-based `page` is resolved against the page references of the
        PDF that will contain the link, whose pages `annotate` has already
        checked it against.

        Args:
            page_references (Sequence[IndirectObject]): References to the pages
                of the PDF that will contain the link, in page order.

        Returns:
            Optional[ArrayObject]: The destination that fits the target page in
                the window, or None if the link has a URI.
        """
        if self.page is None:
            return None

        return ArrayObject([page_references[self.page - 1], NameObject("/Fit")])

    def check_combination(self, subject: str) -> None:
        """
        Checks that the link has exactly one of `uri` and `page`.

        Args:
            subject (str): What the link is, for errors.

        Raises:
            InvalidInputError: If the link has both or neither. It is also a
                `ValueError`.
        """
        if (self.uri is None) == (self.page is None):
            which = "neither" if self.uri is None else "both"
            msg = (
                f"{subject} must have exactly one of 'uri' and 'page', but has {which}."
            )
            raise InvalidInputValueError(msg)
