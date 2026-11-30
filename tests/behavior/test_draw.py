# -*- coding: utf-8 -*-

import os
from io import BytesIO, StringIO

import pytest
from PIL import UnidentifiedImageError
from pypdf import PdfReader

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
            RawElements.RawImage(StringIO("image"), 1, 100, 100, 10, 10),
            TypeError,
            "RawImage at index 1 argument 'image' must give bytes when read, not str",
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


def test_draw_elements_as_given(template_stream):
    def labels():
        text = RawElements.RawText("first", 1, 100, 100)
        yield text
        # changing the element after it was given doesn't change it
        text.text = "second"
        text.y = 200
        yield text

    obj = PdfWrapper(template_stream).draw(labels())

    text = PdfReader(BytesIO(obj.read())).pages[0].extract_text()
    assert "first" in text
    assert "second" in text


def test_draw_iterable_by_index(template_stream):
    elements = [RawElements.RawText("by index", 1, 100, 100)]
    # iterable through __getitem__ only, as iter() accepts
    by_index = type("ByIndex", (), {"__getitem__": lambda _, i: elements[i]})()

    obj = PdfWrapper(template_stream).draw(by_index)

    assert "by index" in PdfReader(BytesIO(obj.read())).pages[0].extract_text()


def test_draw_failure_keeps_pending_changes(template_stream, monkeypatch):
    obj = PdfWrapper(template_stream)
    obj.widgets["test"].tooltip = "pending"
    error = OSError("injected")

    def fail(*_args):
        raise error

    # raised while drawing, after the arguments were checked
    monkeypatch.setattr("PyPDFForm.lib.wrapper.create_watermarks_and_draw", fail)
    with pytest.raises(OSError, match="injected") as raised:
        obj.draw([RawElements.RawText("text", 1, 100, 100)])

    assert raised.value is error
    assert obj.widgets["test"].hooks_to_trigger
    assert PdfWrapper(obj.read()).widgets["test"].tooltip == "pending"


@pytest.mark.parametrize(
    ("image", "original", "message"),
    [
        ("missing.png", FileNotFoundError, "[Errno 2] No such file or directory"),
        # failed with PIL's error while drawing
        (b"not an image", UnidentifiedImageError, "cannot identify image file"),
        # its size can be read, and it failed with an OSError while drawing
        (None, OSError, "image file is truncated"),
    ],
    ids=["missing", "not_an_image", "truncated"],
)
def test_reject_unreadable_raw_image(
    template_stream, image_samples, tmp_path, image, original, message
):
    obj = PdfWrapper(template_stream)
    output = obj.read()
    valid = os.path.join(image_samples, "sample_image.jpg")
    if isinstance(image, str):
        value = str(tmp_path / image)
    elif image is None:
        with open(valid, "rb") as f:
            data = f.read()
        value = data[: len(data) // 2]
    else:
        value = image

    with pytest.raises(InvalidInputError) as error:
        obj.draw(
            [
                RawElements.RawImage(valid, 1, 10, 10, 10, 10),
                RawElements.RawImage(value, 1, 100, 100, 10, 10),
            ]
        )

    # checked before anything is drawn, and still the error reading raised
    assert_error_category(error.value, InvalidInputError, OSError)
    assert isinstance(error.value, original)
    assert isinstance(error.value.__cause__, original)
    assert str(error.value).startswith("RawImage at index 1 argument 'image': ")
    assert message in str(error.value)
    assert obj.read() == output
