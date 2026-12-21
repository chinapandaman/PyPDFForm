# -*- coding: utf-8 -*-

import pytest
from pikepdf import Array, Name

from PyPDFForm import InvalidInputError, PdfWrapper
from tests.support.builders import edit_pdf
from tests.support.checks import assert_error_category


def test_on_open_script(template_stream):
    pdf = PdfWrapper(template_stream, need_appearances=True)
    pdf.on_open_javascript = 'this.getField("test").value = "opened";'

    assert pdf.on_open_javascript == 'this.getField("test").value = "opened";'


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
