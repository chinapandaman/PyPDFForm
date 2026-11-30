# -*- coding: utf-8 -*-

from io import BytesIO

import pytest
from pypdf import PdfReader

from PyPDFForm import BlankPage, Fields, InvalidInputError, PdfWrapper
from tests.support.checks import assert_error_category


def test_widget_coord_resolution():
    obj = PdfWrapper(BlankPage()).bulk_create_fields(
        [
            Fields.TextField("text", 1, 50, 100, width=200, height=150),
            Fields.CheckBoxField("check", 1, 150, 200, size=60),
            Fields.RadioGroup("radio", 1, [400, 500, 600], [450, 550, 650], size=10),
            Fields.DropdownField(
                "dropdown", 1, 400, 100, width=250, height=200, options=["foo", "bar"]
            ),
            Fields.ImageField("image", 1, 300, 400, width=400, height=300),
            Fields.SignatureField("signature", 1, 500, 600, width=600, height=500),
        ]
    )

    assert obj.widgets["text"].page_number == 1
    assert obj.widgets["text"].x == 50
    assert obj.widgets["text"].y == 100
    assert obj.widgets["text"].width == 200
    assert obj.widgets["text"].height == 150

    assert obj.widgets["check"].page_number == 1
    assert obj.widgets["check"].x == 150
    assert obj.widgets["check"].y == 200
    assert obj.widgets["check"].width == 60
    assert obj.widgets["check"].height == 60

    assert obj.widgets["radio"].page_number == 1
    assert obj.widgets["radio"].x == [400, 500, 600]
    assert obj.widgets["radio"].y == [450, 550, 650]
    assert obj.widgets["radio"].width == [10, 10, 10]
    assert obj.widgets["radio"].height == [10, 10, 10]

    assert obj.widgets["dropdown"].page_number == 1
    assert obj.widgets["dropdown"].x == 400
    assert obj.widgets["dropdown"].y == 100
    assert obj.widgets["dropdown"].width == 250
    assert obj.widgets["dropdown"].height == 200

    assert obj.widgets["image"].page_number == 1
    assert obj.widgets["image"].x == 300
    assert obj.widgets["image"].y == 400
    assert obj.widgets["image"].width == 400
    assert obj.widgets["image"].height == 300

    assert obj.widgets["signature"].page_number == 1
    assert obj.widgets["signature"].x == 500
    assert obj.widgets["signature"].y == 600
    assert obj.widgets["signature"].width == 600
    assert obj.widgets["signature"].height == 500


@pytest.mark.parametrize(
    ("kwargs", "builtin", "message"),
    [
        # a margin of 0 drew lines without end
        (
            {"margin": 0},
            ValueError,
            "generate_coordinate_grid argument 'margin' must be greater than 0, not 0",
        ),
        (
            {"margin": -5.5},
            ValueError,
            (
                "generate_coordinate_grid argument 'margin' must be greater than 0, "
                "not -5.5"
            ),
        ),
        (
            {"margin": "100"},
            TypeError,
            (
                "generate_coordinate_grid argument 'margin' must be an integer or "
                "float, not str"
            ),
        ),
        (
            {"margin": 0.125},
            ValueError,
            (
                "generate_coordinate_grid argument 'margin' must give at most "
                "100,000 coordinate labels on this PDF, not 93,029,475"
            ),
        ),
        (
            {"margin": 5e-324},
            ValueError,
            (
                "generate_coordinate_grid argument 'margin' must give at most "
                "100,000 coordinate labels on this PDF, not inf"
            ),
        ),
        (
            {"color": "red"},
            TypeError,
            (
                "generate_coordinate_grid argument 'color' must be a tuple or list of "
                "three numbers, not str"
            ),
        ),
        (
            {"color": (0, 0, 2)},
            ValueError,
            (
                "generate_coordinate_grid argument 'color' component 2 must be from 0 "
                "to 1, not 2"
            ),
        ),
    ],
)
def test_reject_grid_argument(template_stream, kwargs, builtin, message):
    obj = PdfWrapper(template_stream)
    original = obj.read()

    with pytest.raises(InvalidInputError) as error:
        obj.generate_coordinate_grid(**kwargs)

    assert_error_category(error.value, InvalidInputError, builtin)
    assert str(error.value) == f"{message}."
    assert obj.read() == original


def test_grid_label_limit():
    # 100 columns by 1,001 rows of labels, one more row than allowed
    obj = PdfWrapper(BlankPage(width=101, height=1002))

    with pytest.raises(InvalidInputError, match=r"not 100,100\.$"):
        obj.generate_coordinate_grid(margin=1)


@pytest.mark.parametrize(
    ("size", "margin", "labels"),
    [
        # 1 divided by 0.1 gives 9 lines each way, which the limit counts,
        # where adding 0.1 ten times stays below 1 and drew 10
        (1, 0.1, 81),
        # 14 times 0.15 rounds onto the edge of 2.1, so 13 lines each way
        (2.1, 0.15, 169),
    ],
)
def test_grid_draws_the_labels_it_counts(size, margin, labels):
    obj = PdfWrapper(BlankPage(width=size, height=size)).generate_coordinate_grid(
        margin=margin
    )

    contents = PdfReader(BytesIO(obj.read())).pages[0].get_contents()
    assert contents is not None
    assert contents.get_data().count(b" Tj") == labels
