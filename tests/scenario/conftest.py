# -*- coding: utf-8 -*-

import os

import pytest

from PyPDFForm import BlankPage, Fields, PdfWrapper


@pytest.fixture
def pdf_directory(pdf_samples):
    return os.path.join(pdf_samples, "scenario")


@pytest.fixture
def issue_pdf_directory(pdf_directory):
    return os.path.join(pdf_directory, "issues")


@pytest.fixture
def tool_pdf_directory(pdf_directory):
    return os.path.join(pdf_directory, "tools")


@pytest.fixture
def existed_pdf_directory(pdf_directory):
    return os.path.join(pdf_directory, "existed")


@pytest.fixture
def multi_language_pdf_samples(pdf_samples):
    return os.path.join(pdf_samples, "multi_language")


@pytest.fixture
def zh_cn(multi_language_pdf_samples):
    return os.path.join(multi_language_pdf_samples, "zh_cn")


@pytest.fixture
def ko(multi_language_pdf_samples):
    return os.path.join(multi_language_pdf_samples, "ko")


@pytest.fixture
def image_button_templates(sample_template_with_image_field, issue_pdf_directory):
    # image buttons, by the PDF they are in, with the name of the field: the
    # template of #2345, ImageSign in 560.pdf, which has no appearance and
    # fits its icon to its full bounds, and a field that Fields.ImageField
    # creates, with a border and one stream for all three appearances
    with open(os.path.join(issue_pdf_directory, "560.pdf"), "rb") as f:
        issue_560 = f.read()
    created = (
        PdfWrapper(BlankPage())
        .bulk_create_fields(
            [Fields.ImageField("photo", 1, 100, 400, width=300, height=150)]
        )
        .read()
    )
    return {
        "acrobat": (sample_template_with_image_field, "image_1"),
        "560": (issue_560, "ImageSign"),
        "created": (created, "photo"),
    }
