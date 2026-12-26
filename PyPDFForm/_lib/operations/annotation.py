"""
Annotate PDFs: create text, link, text markup, and rubber stamp annotations on
the pages they name.
"""

from typing import cast

from pypdf.generic import ArrayObject, IndirectObject, NameObject

from ..backends.pypdf.adapter import edit_pdf, write_pdf
from ..core.pdf_names import Annots, Dest
from ..model.annotations import AnnotationTypes, LinkAnnotation


def _group_annotations_by_page(
    annotations: list[AnnotationTypes],
) -> dict[int, list[AnnotationTypes]]:
    """
    Groups annotations by their page number.

    Args:
        annotations (list[AnnotationTypes]): A list of annotation objects.

    Returns:
        dict[int, list[AnnotationTypes]]: A dictionary where keys are page
            numbers and values are lists of annotations for that page.
    """
    result = {}
    for annotation in annotations:
        if annotation.page_number not in result:
            result[annotation.page_number] = []
        result[annotation.page_number].append(annotation)
    return result


def _get_annotation_properties(
    annotation: AnnotationTypes,
    page_references: list[IndirectObject],
) -> dict:
    """
    Builds the PDF dictionary of an annotation for a target PDF.

    A link to an internal page gets a destination that refers to the target
    page in `page_references`.

    Args:
        annotation (AnnotationTypes): The annotation object to build.
        page_references (list[IndirectObject]): References to the pages of the
            target PDF, in page order.

    Returns:
        dict: The PDF dictionary of the annotation.
    """
    result = annotation.get_specific_properties()
    if isinstance(annotation, LinkAnnotation):
        destination = annotation.get_destination(page_references)
        if destination is not None:
            result[NameObject(Dest)] = destination
    return result


def create_annotations(
    template: bytes,
    annotations: list[AnnotationTypes],
) -> bytes:
    """
    Creates and adds annotations to a PDF template.

    This function takes a PDF template and a list of annotation objects, builds
    their PDF dictionaries, and appends them to the `/Annots` array for each
    target page. Existing annotations are preserved, and annotation page numbers
    are 1-based. Links to internal pages refer to the target page objects, and
    every annotation is built before any page changes. The annotations' pages,
    including the pages links point to, are pages of the PDF, which `annotate`
    checks before calling this.

    Args:
        template (bytes): The PDF template to add annotations to.
        annotations (list[AnnotationTypes]): A list of annotation objects to be
            added to the PDF.

    Returns:
        bytes: The updated PDF stream with the added annotations.
    """
    writer = edit_pdf(template)
    # Pages in the cloned writer already have indirect references.
    page_references = [
        cast("IndirectObject", page.indirect_reference) for page in writer.pages
    ]
    annotations_by_page = {
        page_num: [
            _get_annotation_properties(annotation, page_references)
            for annotation in page_annotations
        ]
        for page_num, page_annotations in _group_annotations_by_page(
            annotations
        ).items()
    }

    for i, page in enumerate(writer.pages):
        page_num = i + 1
        if page_num not in annotations_by_page:
            continue

        page_annotations = ArrayObject(annotations_by_page[page_num])
        if Annots in page:
            existing = cast("ArrayObject", page[Annots])
            existing += page_annotations
            page[NameObject(Annots)] = existing
        else:
            page[NameObject(Annots)] = page_annotations

    return write_pdf(writer)
