# -*- coding: utf-8 -*-

from io import BytesIO

import pytest
from pypdf import PdfReader, apply_configuration, get_configuration

from PyPDFForm import BlankPage, Fields, InvalidInputError, PdfWrapper
from PyPDFForm.lib.coordinate import check_coordinate_grid
from tests.support.builders import blank_pdf, page_with_content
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


@pytest.mark.parametrize(
    ("pdf", "margin", "message"),
    [
        # US Letter: 86,765 labels, under the label limit
        (PdfWrapper(BlankPage()), 2.36, "not 2,002,762 on page 1"),
        (PdfWrapper(BlankPage()), 2.25, "not 2,195,286 on page 1"),
        (
            PdfWrapper(BlankPage(width=612, height=1064.3)),
            2.55,
            "not 2,300,160 on page 1",
        ),
        (
            PdfWrapper(BlankPage(width=10, height=10)) + PdfWrapper(BlankPage()),
            2.36,
            "not 2,002,762 on page 2",
        ),
        # a page without content: 87,025 labels
        (PdfWrapper(blank_pdf("1.7")), 1.22, "not 2,008,680 on page 1"),
        # the grid fits alone, but not with the page's 11,910 tokens
        (
            PdfWrapper(
                page_with_content(
                    b"BT /F1 12 Tf 40 740 Td (Existing page content) Tj ET\n"
                    + b"".join(
                        b"%d %d m %d %d l S\n"
                        % (25 + i % 20, 30 + i // 20, 28 + i % 20, 33 + i // 20)
                        for i in range(1700)
                    )
                )
            ),
            2.37,
            "not 2,000,995 on page 1",
        ),
        # arrays, dictionaries, a comment, and an inline image: 67 tokens
        (
            PdfWrapper(
                page_with_content(
                    b"% a comment\n"
                    b"/Span << /ActualText (x) /MCID 3 /Nested << /A [1 2 [3 null]] >> >> BDC\n"
                    b"BT /F1 12 Tf 10 10 Td [(A) -120 (B) 30 (C)] TJ ET\nEMC\n"
                    b"[3 2] 0 d 0 0 m 10 10 l S\nq 1 0 0 1 0 0 cm\n"
                    b"BI /W 2 /H 2 /BPC 8 /CS /G /D [1 0] ID \x00\xff\x00\xff EI\nQ\n"
                )
            ),
            2.36,
            "not 2,002,815 on page 1",
        ),
    ],
)
def test_reject_grid_too_dense_to_parse(pdf, margin, message):
    original = pdf.read()

    # pypdf would fail to read the page, for its limit of tokens per content
    # stream
    with pytest.raises(InvalidInputError) as error:
        pdf.generate_coordinate_grid(margin=margin)

    assert_error_category(error.value, InvalidInputError, ValueError)
    assert str(error.value) == (
        "generate_coordinate_grid argument 'margin' must give at most 2,000,000 "
        "content stream tokens on each page with the page's content, the most "
        f"pypdf parses, {message}."
    )
    assert pdf.read() == original


def test_grid_dense_enough_to_parse():
    # US Letter: 86,172 labels, 1,989,099 tokens, the densest such margin
    check_coordinate_grid(
        PdfWrapper(BlankPage()).read(), 2.37, "generate_coordinate_grid"
    )


@pytest.mark.skipif(
    not hasattr(get_configuration(), "stream_parsing_work_maximum_count"),
    reason="pypdf has no limit of tokens per content stream",
)
@pytest.mark.parametrize(("budget", "drawn"), [(28_123, True), (28_122, False)])
def test_grid_tokens_follow_pypdf_configuration(budget, drawn):
    # a US Letter page with 360 tokens of content, and a grid with a margin of
    # 20: 1,170 labels and 69 lines, 27,763 tokens with what merging adds
    obj = PdfWrapper(
        page_with_content(
            b"BT /F1 12 Tf 40 740 Td (Existing page content) Tj ET\n"
            + b"".join(b"%d 30 m %d 33 l S\n" % (25 + i, 28 + i) for i in range(50))
        )
    )

    with apply_configuration(stream_parsing_work_maximum_count=budget):
        if drawn:
            obj.generate_coordinate_grid(margin=20)
        else:
            with pytest.raises(InvalidInputError, match=r"not 28,123 on page 1\.$"):
                obj.generate_coordinate_grid(margin=20)

        # the output is read under the same limit
        page = PdfReader(BytesIO(obj.read())).pages[0]
        assert "Existing page content" in page.extract_text()
        contents = page.get_contents()
        assert contents is not None
        assert contents.get_data().count(b" Tj") == (1171 if drawn else 1)


@pytest.mark.parametrize(
    "budget",
    [
        None,
        pytest.param(
            664,
            marks=pytest.mark.skipif(
                not hasattr(get_configuration(), "stream_parsing_work_maximum_count"),
                reason="pypdf has no limit of tokens per content stream",
            ),
        ),
    ],
)
def test_grid_leaves_out_pages_without_grid(budget):
    # a 100 by 100 point page with 640 tokens of content gets no grid with a
    # margin of 150, so only its content counts against the limit
    obj = PdfWrapper(page_with_content(b"1 w\n" * 320, 100, 100)) + PdfWrapper(
        BlankPage()
    )
    original = PdfReader(BytesIO(obj.read())).pages[0].get_contents()
    assert original is not None

    with apply_configuration(
        **({} if budget is None else {"stream_parsing_work_maximum_count": budget})
    ):
        obj.generate_coordinate_grid(margin=150)

        pages = PdfReader(BytesIO(obj.read())).pages
        first, second = pages[0].get_contents(), pages[1].get_contents()
        assert first is not None
        assert first.get_data() == original.get_data()
        assert second is not None
        assert second.get_data().count(b" Tj") == 20
