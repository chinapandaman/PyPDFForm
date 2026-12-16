# -*- coding: utf-8 -*-

import os
from io import BytesIO

import pytest

from PyPDFForm import CacheControl, InvalidInputError, PdfWrapper


def test_create_pdf_wrapper(static_pdfs):
    pdf = PdfWrapper(os.path.join(static_pdfs, "sample_template.pdf"))

    assert pdf.read()

    with open(os.path.join(static_pdfs, "sample_template.pdf"), "rb+") as template:
        pdf_2 = PdfWrapper(template)

    with open(os.path.join(static_pdfs, "sample_template.pdf"), "rb+") as template:
        pdf_3 = PdfWrapper(template.read())

    assert pdf.read() == pdf_2.read()
    assert pdf.read() == pdf_3.read()


def test_create_need_appearances_wrapper(static_pdfs):
    pdf = PdfWrapper(
        os.path.join(static_pdfs, "sample_template.pdf"), need_appearances=True
    )

    assert getattr(pdf, "need_appearances")
    assert (
        pdf.read()
        != PdfWrapper(os.path.join(static_pdfs, "sample_template.pdf")).read()
    )


def test_create_generate_appearance_streams_wrapper(static_pdfs):
    pdf = PdfWrapper(
        os.path.join(static_pdfs, "sample_template.pdf"),
        generate_appearance_streams=True,
    )

    assert getattr(pdf, "generate_appearance_streams")
    assert getattr(pdf, "need_appearances")
    assert (
        pdf.read()
        != PdfWrapper(os.path.join(static_pdfs, "sample_template.pdf")).read()
    )


def test_use_full_widget_name(static_pdfs):
    pdf = PdfWrapper(
        os.path.join(static_pdfs, "sample_template_with_full_key.pdf"),
        use_full_widget_name=True,
    )

    assert getattr(pdf, "use_full_widget_name")
    assert "Gain de 2 classes.0" in pdf.widgets
    assert "0" not in pdf.widgets


def test_write_io(static_pdfs):
    buff = BytesIO()

    pdf = PdfWrapper(os.path.join(static_pdfs, "sample_template.pdf"))
    pdf.write(buff)

    buff.seek(0)

    assert buff.read() == pdf.read()


def test_handle_errors(static_pdfs):
    pdf = PdfWrapper(os.path.join(static_pdfs, "sample_template.pdf"))

    with pytest.raises(InvalidInputError) as error:
        pdf.widgets["check"].max_length = 5

    assert str(error.value) == (
        "Checkbox field 'check' does not support property 'max_length'."
    )


def test_handle_errors_reading_files(static_pdfs, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    pdf = PdfWrapper(os.path.join(static_pdfs, "sample_template_with_image_field.pdf"))

    with pytest.raises(InvalidInputError) as error:
        pdf.fill({"image_1": "missing.png"})

    assert str(error.value) == (
        "Image field 'image_1': [Errno 2] No such file or directory: 'missing.png'"
    )
    assert isinstance(error.value, FileNotFoundError)


def test_worker_caches(static_pdfs):
    template = os.path.join(static_pdfs, "sample_template.pdf")
    try:
        pdf = PdfWrapper(template).fill({"test": "first"})
        CacheControl.clear()
        assert PdfWrapper(pdf.read()).data["test"] == "first"

        CacheControl.disable()
        assert not CacheControl.is_enabled()
        pdf = PdfWrapper(template).fill({"test": "second"})
        assert PdfWrapper(pdf.read()).data["test"] == "second"
    finally:
        CacheControl.enable()
