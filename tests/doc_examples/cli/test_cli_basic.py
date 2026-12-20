# -*- coding: utf-8 -*-

import os
import shutil

import pytest
from pypdf import PdfReader
from pypdf.generic import DictionaryObject
from typer.testing import CliRunner

from PyPDFForm.cli.root import cli_app
from PyPDFForm.lib.constants import AcroForm
from tests.support.checks import assert_cli_error

runner = CliRunner()


@pytest.mark.cli_test
def test_json_file_input_for_fill(
    expected_pdfs, static_pdfs, json_samples, tmp_path, expect_pdf
):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_text_check.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "-f",
            os.path.join(json_samples, "test_fill_text_check.json"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_need_appearances_option(static_pdfs, tmp_path):
    output_path = os.path.join(tmp_path, "output.pdf")
    result = runner.invoke(
        cli_app,
        [
            "--need-appearances",
            "update",
            "title",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "-t",
            "My PDF",
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    reader = PdfReader(output_path)
    assert reader.root_object[AcroForm]["/NeedAppearances"]


@pytest.mark.cli_test
def test_generate_appearance_streams_option(static_pdfs, tmp_path):
    output_path = os.path.join(tmp_path, "output.pdf")
    result = runner.invoke(
        cli_app,
        [
            "--generate-appearance-streams",
            "update",
            "title",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "-t",
            "My PDF",
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    reader = PdfReader(output_path)
    form = reader.root_object[AcroForm]
    assert isinstance(form, DictionaryObject)
    assert "/NeedAppearances" not in form


@pytest.mark.cli_test
def test_use_full_widget_name_option(static_pdfs):
    result = runner.invoke(
        cli_app,
        [
            "--use-full-widget-name",
            "inspect",
            "location",
            os.path.join(static_pdfs, "sample_template_with_full_key.pdf"),
            "--field",
            "Gain de 2 classes.0",
        ],
    )
    assert result.exit_code == 0


@pytest.mark.cli_test
def test_handle_errors(static_pdfs, tmp_path):
    pdf_path = tmp_path / "sample_template.pdf"
    shutil.copyfile(os.path.join(static_pdfs, "sample_template.pdf"), pdf_path)
    original = pdf_path.read_bytes()

    result = runner.invoke(
        cli_app,
        ["update", "field", str(pdf_path), "--field", "check", "--max_length", "5"],
    )

    assert_cli_error(
        result,
        "Invalid value for --field: Checkbox field 'check' does not support property",
        "'max_length'.",
    )
    assert pdf_path.read_bytes() == original
