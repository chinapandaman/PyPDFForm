# -*- coding: utf-8 -*-

from io import BytesIO

import pytest
from pikepdf import Dictionary, Name, Pdf

from PyPDFForm import (
    Annotations,
    Fields,
    InvalidInputError,
    PdfArray,
    PdfWrapper,
    RawElements,
)
from tests.support.checks import assert_error_category, get_link_targets


def test_link_page_destinations(template_stream):
    with Pdf.open(BytesIO(template_stream)) as pdf:
        # Links from another tool: a GoTo action and a link to its own page.
        pdf.pages[0].Annots.append(
            pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Link,
                    Rect=[0, 0, 10, 10],
                    BS=Dictionary(W=1, D=[3]),
                    A=Dictionary(
                        S=Name.GoTo, D=[pdf.pages[2].obj, Name.XYZ, 0, 500, 0]
                    ),
                )
            )
        )
        pdf.pages[1].Annots.append(
            pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Link,
                    Rect=[0, 0, 10, 10],
                    Dest=[pdf.pages[1].obj, Name.Fit],
                )
            )
        )
        stream = BytesIO()
        pdf.save(stream)

    linked = PdfWrapper(stream.getvalue()).annotate(
        [
            Annotations.LinkAnnotation(1, 70, 705, 95, 20, page=2),
            Annotations.LinkAnnotation(1, 70, 600, 95, 20, uri="https://example.com/"),
        ]
    )
    targets = [
        (1, 3, ["/XYZ", "0", "500", "0"]),
        (1, 2, ["/Fit"]),
        (1, "https://example.com/", []),
        (2, 2, ["/Fit"]),
    ]
    shifted = [
        (page + 3, target + 3 if isinstance(target, int) else target, view)
        for page, target, view in targets
    ]
    other = PdfWrapper(template_stream)
    merged, _ = PdfArray([other, linked]).merge()

    assert get_link_targets(linked.read()) == targets
    assert get_link_targets(merged.read()) == shifted
    for pdfs, expected in (
        ([linked, other], targets),
        ([other, linked, other], shifted),
    ):
        assert get_link_targets(PdfArray(pdfs).merge().pdf.read()) == expected
    assert get_link_targets(PdfWrapper(merged.read()).pages[3].read()) == [
        (1, "https://example.com/", [])
    ]
    assert get_link_targets(linked.pages[1].read()) == [(1, 1, ["/Fit"])]
    with Pdf.open(BytesIO(merged.read())) as pdf:
        assert [
            list(annot.BS.D)
            for page in pdf.pages
            for annot in page.get("/Annots", [])
            if "/BS" in annot and "/D" in annot.BS
        ] == [[3]]

    for result in (
        PdfWrapper(linked.read()).draw([RawElements.RawText("drawn", 1, 100, 100)]),
        PdfWrapper(linked.read()).generate_coordinate_grid(),
    ):
        assert get_link_targets(result.read()) == targets
        assert get_link_targets(PdfWrapper(result.read()).read()) == targets


def test_invalid_link_page(template_stream):
    form = PdfWrapper(template_stream)
    stream = form.read()
    for page_number, page, argument, value in (
        (1, 0, "page", 0),
        (1, 4, "page", 4),
        (9, 4, "page_number", 9),
    ):
        with pytest.raises(
            ValueError,
            match=rf"^LinkAnnotation at index 1 argument '{argument}' must be a page of the PDF, from 1 to 3, not {value}\.$",
        ):
            form.annotate(
                [
                    Annotations.TextAnnotation(1, 100, 100, contents="not added"),
                    Annotations.LinkAnnotation(page_number, 70, 705, 95, 20, page=page),
                ]
            )

        assert form.read() == stream


@pytest.mark.parametrize(
    ("annotation", "builtin", "message"),
    [
        (
            Annotations.TextAnnotation(4, 100, 100),
            ValueError,
            (
                "TextAnnotation at index 1 argument 'page_number' must be a page of "
                "the PDF, from 1 to 3, not 4"
            ),
        ),
        (
            Annotations.TextAnnotation(1, "100", 100),  # type: ignore
            TypeError,
            (
                "TextAnnotation at index 1 argument 'x' must be an integer or float, "
                "not str"
            ),
        ),
        (
            Annotations.TextAnnotation(1, 100, 100, contents=None),  # type: ignore
            TypeError,
            "TextAnnotation at index 1 argument 'contents' cannot be None",
        ),
        (
            Annotations.TextAnnotation(1, 100, 100, title=5),  # type: ignore
            TypeError,
            "TextAnnotation at index 1 argument 'title' must be a string, not int",
        ),
        (
            Annotations.TextAnnotation(1, 100, 100, icon="Note"),
            ValueError,
            (
                "TextAnnotation at index 1 argument 'icon' must be one of '/Note', "
                "'/Comment', '/Help', '/Key', or '/Insert', not 'Note'"
            ),
        ),
        (
            Annotations.HighlightAnnotation(1, 100, 100, width=-1),
            ValueError,
            (
                "HighlightAnnotation at index 1 argument 'width' must be at least 0, "
                "not -1"
            ),
        ),
        (
            Annotations.RubberStampAnnotation(1, 100, 100, name="/Custom"),
            ValueError,
            (
                "RubberStampAnnotation at index 1 argument 'name' must be one of "
                "'/Approved', '/Experimental', '/NotApproved', '/AsIs', '/Expired', "
                "'/NotForPublicRelease', '/Confidential', '/Final', '/Sold', "
                "'/Departmental', '/ForComment', '/TopSecret', '/Draft', or "
                "'/ForPublicRelease', not '/Custom'"
            ),
        ),
        (
            Annotations.LinkAnnotation(1, 100, 100, uri="https://a", page=2),
            ValueError,
            (
                "LinkAnnotation at index 1 must have exactly one of 'uri' and 'page', "
                "but has both"
            ),
        ),
        (
            Annotations.LinkAnnotation(1, 100, 100),
            ValueError,
            (
                "LinkAnnotation at index 1 must have exactly one of 'uri' and 'page', "
                "but has neither"
            ),
        ),
        (
            Annotations.LinkAnnotation(1, 100, 100, page=2.0),  # type: ignore
            TypeError,
            "LinkAnnotation at index 1 argument 'page' must be an integer, not float",
        ),
    ],
)
def test_reject_annotation_argument(template_stream, annotation, builtin, message):
    form = PdfWrapper(template_stream)
    stream = form.read()

    with pytest.raises(InvalidInputError) as error:
        form.annotate([Annotations.TextAnnotation(1, 100, 100), annotation])

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == f"{message}."
    assert form.read() == stream


@pytest.mark.parametrize(
    ("annotations", "message"),
    [
        (
            Annotations.TextAnnotation(1, 100, 100),
            (
                "annotate argument 'annotations' must be a list, tuple, or other "
                "iterable, not TextAnnotation"
            ),
        ),
        (
            [Fields.TextField("new", 1, 100, 100)],
            (
                "annotate argument 'annotations' item 0 must be an annotation, such as "
                "Annotations.TextAnnotation, not TextField"
            ),
        ),
    ],
)
def test_reject_annotations_argument(template_stream, annotations, message):
    form = PdfWrapper(template_stream)

    with pytest.raises(InvalidInputError) as error:
        form.annotate(annotations)

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == f"{message}."


def test_annotation_argument_boundaries(template_stream):
    form = PdfWrapper(template_stream).annotate(
        [
            Annotations.TextAnnotation(
                3, -10, 0, width=0, height=0, icon=Annotations.TextAnnotation.key_icon
            ),
            Annotations.LinkAnnotation(1, 70, 705, 95, 20, page=3),
            Annotations.RubberStampAnnotation(
                2, 100, 100, name=Annotations.RubberStampAnnotation.for_public_release
            ),
        ]
    )

    with Pdf.open(BytesIO(form.read())) as pdf:
        assert [
            [
                str(annot.Subtype)
                for annot in page.get("/Annots", [])
                if annot.Subtype != "/Widget"
            ]
            for page in pdf.pages
        ] == [["/Link"], ["/Stamp"], ["/Text"]]
