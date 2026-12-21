# -*- coding: utf-8 -*-

import pytest
from pikepdf import Array, Dictionary, Name, Stream, String

from PyPDFForm import InvalidInputError, PdfWrapper
from tests.support.builders import edit_pdf
from tests.support.checks import assert_error_category


def test_empty_wrapper_has_no_open_script():
    assert PdfWrapper().on_open_javascript is None


def test_on_open_script(template_stream):
    pdf = PdfWrapper(template_stream, need_appearances=True)
    pdf.on_open_javascript = 'this.getField("test").value = "opened";'

    assert pdf.on_open_javascript == 'this.getField("test").value = "opened";'


@pytest.mark.parametrize(
    ("make_script", "expected"),
    [
        (lambda pdf: pdf.make_indirect(String('app.alert("hi");')), 'app.alert("hi");'),
        (lambda pdf: Stream(pdf, b'app.alert("hi");'), 'app.alert("hi");'),
        (
            lambda pdf: Stream(
                pdf, b"\xfe\xff" + 'app.alert("你好");'.encode("utf-16-be")
            ),
            'app.alert("你好");',
        ),
        (lambda pdf: Stream(pdf, b"\x9f"), None),
        (lambda pdf: Name.Invalid, None),
    ],
    ids=["indirect-string", "stream", "unicode-stream", "undecodable", "name"],
)
def test_on_open_script_source(template_stream, make_script, expected):
    def set_action(pdf):
        pdf.Root.OpenAction = Dictionary(S=Name.JavaScript, JS=make_script(pdf))

    pdf = PdfWrapper(edit_pdf(template_stream, set_action))
    assert pdf.on_open_javascript == expected


def test_on_open_destination_has_no_script(template_stream):
    def set_destination(pdf):
        pdf.Root.OpenAction = Array([pdf.pages[0].obj, Name.Fit])

    pdf = PdfWrapper(edit_pdf(template_stream, set_destination))
    assert pdf.on_open_javascript is None


def test_on_open_script_title_coexist(template_stream):
    pdf = PdfWrapper(template_stream, title="My PDF")
    pdf.on_open_javascript = 'this.getField("test").value = "opened";'

    assert pdf.title == "My PDF"
    assert pdf.on_open_javascript == 'this.getField("test").value = "opened";'


@pytest.mark.parametrize("value", [None, 5])
def test_reject_on_open_script(template_stream, value):
    # None wrote an empty script, and 5 an empty one too
    pdf = PdfWrapper(template_stream)
    output = pdf.read()

    with pytest.raises(InvalidInputError) as error:
        pdf.on_open_javascript = value

    assert_error_category(error.value, InvalidInputError, TypeError)
    assert str(error.value) == (
        "PdfWrapper property 'on_open_javascript' must be a string or a "
        f"readable file object, not {type(value).__name__}."
    )
    assert pdf.read() == output
