# -*- coding: utf-8 -*-

import json
import os

import pytest
from typer.testing import CliRunner

from PyPDFForm import PdfWrapper
from PyPDFForm.cli.root import cli_app

runner = CliRunner()


@pytest.mark.cli_test
def test_blank_page(expected_pdfs, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_utils", "test_blank_page.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "blank",
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path, timestamped=True)


@pytest.mark.cli_test
def test_blank_page_custom_dimensions(expected_pdfs, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs,
        "doc_examples",
        "lib",
        "test_utils",
        "test_blank_page_custom_dimensions.pdf",
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "blank",
            "-o",
            output_path,
            "--width",
            "595.35",
            "--height",
            "841.995",
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path, timestamped=True)


@pytest.mark.cli_test
def test_blank_page_multiply(expected_pdfs, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs,
        "doc_examples",
        "lib",
        "test_utils",
        "test_blank_page_multiply.pdf",
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        ["create", "blank", "-o", output_path, "-c", "3"],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path, timestamped=True)


@pytest.mark.cli_test
def test_extract_pages(static_pdfs, expected_pdfs, yaml_samples, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_utils", "test_extract_pages.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    extract_result = runner.invoke(
        cli_app,
        [
            "create",
            "extract",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "--start",
            "1",
            "--end",
            "1",
            "-o",
            output_path,
        ],
    )
    assert extract_result.exit_code == 0

    fill_result = runner.invoke(
        cli_app,
        [
            "fill",
            output_path,
            "-f",
            os.path.join(yaml_samples, "test_extract_pages.yaml"),
            "-o",
            output_path,
        ],
    )
    assert fill_result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_merge(static_pdfs, pdf_samples, tmp_path, expected_pdfs, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_utils", "test_merge.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "merge",
            os.path.join(pdf_samples, "dummy.pdf"),
            os.path.join(static_pdfs, "sample_template.pdf"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_reorg_pages(static_pdfs, pdf_samples, tmp_path, expected_pdfs, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_utils", "test_reorg_pages.pdf"
    )
    first_page_path = os.path.join(tmp_path, "first_page.pdf")
    remaining_pages_path = os.path.join(tmp_path, "remaining_pages.pdf")
    output_path = os.path.join(tmp_path, "output.pdf")

    first_page_result = runner.invoke(
        cli_app,
        [
            "create",
            "extract",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "--start",
            "1",
            "--end",
            "1",
            "-o",
            first_page_path,
        ],
    )
    assert first_page_result.exit_code == 0

    remaining_pages_result = runner.invoke(
        cli_app,
        [
            "create",
            "extract",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "--start",
            "2",
            "-o",
            remaining_pages_path,
        ],
    )
    assert remaining_pages_result.exit_code == 0

    combine_result = runner.invoke(
        cli_app,
        [
            "create",
            "merge",
            first_page_path,
            os.path.join(pdf_samples, "dummy.pdf"),
            remaining_pages_path,
            "-o",
            output_path,
        ],
    )
    assert combine_result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_merge_duplicate_names(static_pdfs, tmp_path):
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "merge",
            os.path.join(static_pdfs, "sample_template.pdf"),
            os.path.join(static_pdfs, "sample_template.pdf"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    names = json.loads(result.stdout)
    assert names[1]["test"] == "test-1"
    merged = PdfWrapper(output_path)
    assert sorted(merged.widgets) == sorted([*names[0].values(), *names[1].values()])


@pytest.mark.cli_test
def test_merge_collisions_error(
    static_pdfs, pdf_samples, tmp_path, expected_pdfs, expect_pdf
):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_utils", "test_merge.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "create",
            "merge",
            os.path.join(pdf_samples, "dummy.pdf"),
            os.path.join(static_pdfs, "sample_template.pdf"),
            "-o",
            output_path,
            "--collisions",
            "error",
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f:
        expect_pdf(f.read(), same_as=expected_path)


@pytest.mark.cli_test
def test_change_version(static_pdfs, tmp_path):
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "update",
            "version",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "-v",
            "2.0",
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    assert PdfWrapper(output_path).version == "2.0"
