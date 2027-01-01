import json
import os

import pytest
import yaml
from typer.testing import CliRunner

from PyPDFForm import PdfWrapper
from PyPDFForm._cli import signing
from PyPDFForm._cli.root import cli_app
from tests.support.builders import get_fingerprint, make_digital_id, make_signer
from tests.support.checks import (
    assert_ready_to_sign,
    assert_signed_field,
    assert_signed_revisions,
)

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


def _write_signing_data(tmp_path, data, password):
    # writes signer.p12, a digital ID of Jane Roe with this password, and
    # data.yaml, with the ID's path as each value that is None, and returns
    # the path of data.yaml
    identity_path = os.path.join(tmp_path, "signer.p12")
    with open(identity_path, "wb") as f:
        f.write(make_digital_id(*make_signer("Jane Roe"), password=password))
    data_path = os.path.join(tmp_path, "data.yaml")
    with open(data_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {k: identity_path if v is None else v for k, v in data.items()},
            f,
            allow_unicode=True,
        )
    return data_path


@pytest.mark.cli_test
def test_fill_sig_digital_id(static_pdfs, tmp_path):
    data_path = _write_signing_data(tmp_path, {"signature": None}, b"secret")
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_signature.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
            "--signature-passwords-from-stdin",
        ],
        input=json.dumps({"signature": "secret"}),
    )
    assert result.exit_code == 0, result.output

    with open(output_path, "rb") as f:
        assert_signed_field(f.read(), "signature", get_fingerprint("Jane Roe"))


@pytest.mark.cli_test
def test_fill_and_sign(static_pdfs, tmp_path):
    data_path = _write_signing_data(
        tmp_path,
        {"Nom Prénom P5": "Jane Roe", "Fait à": "Paris", "Signature17": None},
        b"secret",
    )
    output_path = os.path.join(tmp_path, "output.pdf")

    result = runner.invoke(
        cli_app,
        [
            "--generate-appearance-streams",
            "fill",
            os.path.join(static_pdfs, "sample_template_with_full_key.pdf"),
            "-f",
            data_path,
            "-o",
            output_path,
            "--signature-passwords-from-stdin",
        ],
        input=json.dumps({"Signature17": "secret"}),
    )
    assert result.exit_code == 0, result.output

    with open(output_path, "rb") as f:
        stream = f.read()
    assert_signed_field(stream, "Signature17", get_fingerprint("Jane Roe"))
    assert_ready_to_sign(stream)
    assert PdfWrapper(stream).data["Fait à"] == "Paris"


@pytest.mark.cli_test
def test_fill_sig_several_signers(static_pdfs, tmp_path, monkeypatch):
    # the CLI asks for Jane's password, then John's, and signs Signature19
    # first
    for name, signer in (("john", "John Doe"), ("jane", "Jane Roe")):
        with open(os.path.join(tmp_path, f"{name}.p12"), "wb") as f:
            f.write(make_digital_id(*make_signer(signer), password=name.encode()))
    with open(os.path.join(tmp_path, "data.yaml"), "w", encoding="utf-8") as f:
        f.write("Signature19: jane.p12\nSignature17: john.p12\n")
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return "jane" if "Signature19" in prompt else "john"

    monkeypatch.setattr(signing, "getpass", ask)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        cli_app,
        [
            "fill",
            os.path.join(static_pdfs, "sample_template_with_full_key.pdf"),
            "-f",
            "data.yaml",
            "-o",
            "output.pdf",
        ],
    )
    assert result.exit_code == 0, result.output

    assert ["Signature19" in each for each in prompts] == [True, False]
    with open(os.path.join(tmp_path, "output.pdf"), "rb") as f:
        assert_signed_revisions(
            f.read(),
            [
                ("Signature19", get_fingerprint("Jane Roe")),
                ("Signature17", get_fingerprint("John Doe")),
            ],
        )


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
