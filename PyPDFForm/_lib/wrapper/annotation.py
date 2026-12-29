"""Annotate the pages of a `PdfWrapper`, as the Annotate PDFs page describes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from ..core.rules.arguments import check_placements
from ..model.annotations import AnnotationTypes
from ..operations.annotation import create_annotations
from .core import WrapperCore

if TYPE_CHECKING:
    from collections.abc import Sequence


class AnnotationMethods(WrapperCore):
    """The method that annotates pages."""

    def annotate(self, annotations: Sequence[AnnotationTypes]) -> Self:
        """
        Adds annotations to the PDF.

        This method allows you to add various types of annotations (e.g., text
        annotations/sticky notes) to the PDF pages. The annotation objects are
        converted to PDF dictionaries and appended to the target pages.

        Every argument of every annotation, including its page, is checked
        before any annotation is added, so an annotation that can't be added
        adds none.

        Args:
            annotations (Sequence[AnnotationTypes]): A list of annotation objects
                to be added to the PDF.

        Returns:
            PdfWrapper: The `PdfWrapper` object, allowing for method chaining.

        Raises:
            InvalidInputError: If an item isn't an annotation, an argument is of
                the wrong type or out of range, a page isn't a page of the PDF,
                or a link doesn't have exactly one of `uri` and `page`. The
                error names the annotation by its position and is also a
                `TypeError` for a value of the wrong type and a `ValueError`
                otherwise.
            InvalidOperationError: If the PDF is signed, whatever the arguments.
                Nothing is changed. It is also a `ValueError`.
        """

        self._check_unsigned("Cannot add annotations")
        annotations = check_placements(
            annotations,
            AnnotationTypes,
            "annotate argument 'annotations'",
            "an annotation, such as Annotations.TextAnnotation",
            self._page_count,
        )
        with self._restore_on_failure():
            self._stream = create_annotations(self._stream, annotations)

        return self
