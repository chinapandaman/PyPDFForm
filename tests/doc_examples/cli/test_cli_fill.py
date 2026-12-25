# -*- coding: utf-8 -*-

import os

import pytest
from typer.testing import CliRunner

from PyPDFForm.cli.root import cli_app

runner = CliRunner()


@pytest.mark.cli_test
def test_fill_dynamic_options(expected_pdfs, static_pdfs, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_text_check.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template.pdf"),
            "--test",
            "test_1",
            "--check",
            "true",
            "--test_2",
            "test_2",
            "--check_2",
            "false",
            "--test_3",
            "test_3",
            "--check_3",
            "true",
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_text_check(
    expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf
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
            os.path.join(yaml_samples, "test_fill_text_check.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_radio(expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_radio.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_radio_button.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_radio.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_dropdown(expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_dropdown.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_dropdown.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_dropdown.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_dropdown_via_str(
    expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf
):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_dropdown.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_dropdown.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_dropdown_via_str.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_sig(expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_sig.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_signature.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_sig.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_sig_ratio(expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_sig_ratio.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_signature.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_sig_ratio.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_image(expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_image.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_image_field.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_image.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_image_ratio(
    expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf
):
    expected_path = os.path.join(
        expected_pdfs, "doc_examples", "lib", "test_fill", "test_fill_image_ratio.pdf"
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_image_field.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_image_ratio.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)


@pytest.mark.cli_test
def test_fill_image_draw_on_page(
    expected_pdfs, static_pdfs, yaml_samples, tmp_path, expect_pdf
):
    expected_path = os.path.join(
        expected_pdfs,
        "doc_examples",
        "lib",
        "test_fill",
        "test_fill_image_draw_on_page.pdf",
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_image_field.pdf"),
            "-f",
            os.path.join(yaml_samples, "test_fill_image_draw_on_page.yaml"),
            "-o",
            output_path,
        ],
    )
    assert result.exit_code == 0

    with open(output_path, "rb") as f2:
        actual = f2.read()

        expect_pdf(actual, same_as=expected_path)
