# -*- coding: utf-8 -*-

import os

import pytest

from PyPDFForm import Fields, InvalidInputError, PdfWrapper, RawElements
from tests.support.checks import assert_error_category


@pytest.mark.parametrize(
    ("element", "builtin", "message"),
    [
        (
            RawElements.RawText("text", 0, 100, 100),
            ValueError,
            (
                "RawText at index 1 argument 'page_number' must be a page of the PDF, "
                "from 1 to 3, not 0"
            ),
        ),
        (
            RawElements.RawText(5, 1, 100, 100),  # type: ignore
            TypeError,
            "RawText at index 1 argument 'text' must be a string, not int",
        ),
        (
            RawElements.RawText("text", 1, 100, 100, font=None),  # type: ignore
            TypeError,
            "RawText at index 1 argument 'font' cannot be None",
        ),
        (
            RawElements.RawText("text", 1, 100, 100, font="missing"),
            ValueError,
            (
                "RawText at index 1 argument 'font' must be a registered font or a "
                "standard PDF font, such as 'Helvetica', not 'missing'"
            ),
        ),
        (
            RawElements.RawText("text", 1, 100, 100, font_size=-1),
            ValueError,
            "RawText at index 1 argument 'font_size' must be at least 0, not -1",
        ),
        (
            RawElements.RawText("text", 1, 100, 100, font_color=(1, 0, 0, 1)),
            ValueError,
            (
                "RawText at index 1 argument 'font_color' must have three components, "
                "not 4"
            ),
        ),
        (
            RawElements.RawImage(5, 1, 100, 100, 10, 10),  # type: ignore
            TypeError,
            (
                "RawImage at index 1 argument 'image' must be bytes, a file path, or a "
                "readable file object, not int"
            ),
        ),
        (
            RawElements.RawImage(b"image", 1, 100, 100, 10, 10, rotation="90"),  # type: ignore
            TypeError,
            (
                "RawImage at index 1 argument 'rotation' must be an integer or float, "
                "not str"
            ),
        ),
        (
            RawElements.RawLine(1, 0, 0, 10, 10, color=(1, 0)),
            ValueError,
            "RawLine at index 1 argument 'color' must have three components, not 2",
        ),
        (
            RawElements.RawRectangle(1, 0, 0, 10, 10, fill_color="red"),  # type: ignore
            TypeError,
            (
                "RawRectangle at index 1 argument 'fill_color' must be a tuple or list "
                "of three numbers, not str"
            ),
        ),
        (
            RawElements.RawCircle(1, 50, 50, -1),
            ValueError,
            "RawCircle at index 1 argument 'radius' must be at least 0, not -1",
        ),
        (
            RawElements.RawEllipse(1, 0, 0, float("nan"), 10),
            ValueError,
            "RawEllipse at index 1 argument 'x2' must be finite, not nan",
        ),
    ],
)
def test_reject_raw_element_argument(template_stream, element, builtin, message):
    obj = PdfWrapper(template_stream)
    original = obj.read()

    # the valid text before the invalid element isn't drawn either
    with pytest.raises(InvalidInputError) as error:
        obj.draw([RawElements.RawText("valid", 1, 100, 100), element])

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == f"{message}."
    assert obj.read() == original


@pytest.mark.parametrize(
    ("elements", "message"),
    [
        (
            RawElements.RawText("text", 1, 100, 100),
            (
                "draw argument 'elements' must be a list, tuple, or other iterable, "
                "not RawText"
            ),
        ),
        (
            [Fields.TextField("new", 1, 100, 100)],
            (
                "draw argument 'elements' item 0 must be a raw element, such as "
                "RawElements.RawText, not TextField"
            ),
        ),
    ],
)
def test_reject_elements_argument(template_stream, elements, message):
    obj = PdfWrapper(template_stream)

    with pytest.raises(InvalidInputError) as error:
        obj.draw(elements)

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == f"{message}."


def test_draw_argument_boundaries(template_stream, image_samples, sample_font_stream):
    obj = PdfWrapper(template_stream).register_font("registered", sample_font_stream)
    original = obj.read()

    obj.draw(
        each
        for each in [
            RawElements.RawText("standard", 3, -10, 0, font="Courier-Bold"),
            RawElements.RawText("registered", 1, 100, 100, font="registered"),
            RawElements.RawImage(
                os.path.join(image_samples, "sample_image.jpg"),
                2,
                100,
                100,
                0,
                0,
                rotation=-90,
            ),
            RawElements.RawRectangle(1, 0, 0, 10, 10, color=[0, 0, 1]),
            RawElements.RawCircle(1, 50, 50, 0, fill_color=(0, 1, 0)),
        ]
    )

    assert obj.read() != original


def test_draw_without_pages():
    with pytest.raises(InvalidInputError) as error:
        PdfWrapper().draw([RawElements.RawText("text", 1, 100, 100)])

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        "RawText at index 0 argument 'page_number' must be a page of the PDF, "
        "which has no pages, not 1."
    )
