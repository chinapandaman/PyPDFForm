import json
import os

import pytest
import yaml
from typer.testing import CliRunner

from PyPDFForm import PdfWrapper
from PyPDFForm._cli import signing
from PyPDFForm._cli.root import cli_app
from tests.support.builders import (
    get_fingerprint,
    make_digital_id,
    make_signed,
    make_signer,
    with_form_entry,
    with_signature_field,
)
from tests.support.checks import assert_cli_error, assert_signed_field

runner = CliRunner()

PASSWORD = "pässwörd-2392"
# a terminal wide enough that no error message wraps
WIDE = {"COLUMNS": "250"}
PROMPT = "Password for the digital ID of signature field '{key}' (Enter for none): "
NO_TERMINAL = (
    "Cannot ask for the password of the digital ID of signature field "
    "'signature' without a terminal."
)


@pytest.fixture
def template(tmp_path, sample_template_with_signature):
    path = tmp_path / "input.pdf"
    path.write_bytes(sample_template_with_signature)
    return path


@pytest.fixture
def identity(tmp_path):
    # Jane Roe's digital ID, protected by PASSWORD
    path = tmp_path / "signer.p12"
    path.write_bytes(
        make_digital_id(*make_signer("Jane Roe"), password=PASSWORD.encode())
    )
    return path


@pytest.fixture
def unprotected(tmp_path):
    # John Doe's digital ID, without a password
    path = tmp_path / "unprotected.p12"
    path.write_bytes(make_digital_id(*make_signer("John Doe")))
    return path


@pytest.fixture
def no_prompt(monkeypatch):
    # fails a test that asks for a password
    def ask(prompt):
        pytest.fail(f"asked {prompt!r}")

    monkeypatch.setattr(signing, "getpass", ask)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)


@pytest.fixture
def terminal(monkeypatch):
    # a terminal on which each password asked for is the next of "answers",
    # or raises it if it is an exception; returns the prompts asked
    prompts = []
    answers = []

    def ask(prompt):
        prompts.append(prompt)
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(signing, "getpass", ask)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)
    return prompts, answers


def _fill(tmp_path, pdf, data, *options, stdin=None, output="output.pdf"):
    # runs `pypdfform fill` with the data as a YAML file
    data_path = tmp_path / "data.yaml"
    data_path.write_text(
        yaml.safe_dump(
            {k: str(v) if isinstance(v, os.PathLike) else v for k, v in data.items()},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    arguments = ["fill", str(pdf), "-f", str(data_path), *options]
    if output is not None:
        arguments += ["-o", str(tmp_path / output)]
    return runner.invoke(cli_app, arguments, input=stdin, env=WIDE)


def _assert_signed(path, signer="Jane Roe", name="signature"):
    with open(path, "rb") as f:
        stream = f.read()
    assert_signed_field(stream, name, get_fingerprint(signer))
    return stream


@pytest.mark.usefixtures("no_prompt")
def test_sign_with_password_from_stdin(tmp_path, template, identity):
    result = _fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
    )

    assert result.exit_code == 0, result.output
    _assert_signed(tmp_path / "output.pdf")
    assert PASSWORD not in result.output


@pytest.mark.usefixtures("no_prompt")
def test_sign_without_password_from_stdin(tmp_path, template, unprotected):
    result = _fill(
        tmp_path,
        template,
        {"signature": unprotected},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": None}),
    )

    assert result.exit_code == 0, result.output
    _assert_signed(tmp_path / "output.pdf", "John Doe")


@pytest.mark.usefixtures("no_prompt")
def test_sign_with_nested_entry(tmp_path, template, identity):
    result = _fill(
        tmp_path,
        template,
        {"signature": {"path": str(identity)}},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
    )

    assert result.exit_code == 0, result.output
    _assert_signed(tmp_path / "output.pdf")


def test_sign_with_password_prompt(tmp_path, template, identity, terminal):
    prompts, answers = terminal
    answers.append(PASSWORD)

    result = _fill(tmp_path, template, {"signature": identity})

    assert result.exit_code == 0, result.output
    assert prompts == [PROMPT.format(key="signature")]
    _assert_signed(tmp_path / "output.pdf")
    assert PASSWORD not in result.output


def test_enter_means_no_password(tmp_path, template, unprotected, terminal):
    prompts, answers = terminal
    answers.append("")

    result = _fill(tmp_path, template, {"signature": unprotected})

    assert result.exit_code == 0, result.output
    _assert_signed(tmp_path / "output.pdf", "John Doe")


def test_sign_in_place(tmp_path, template, identity):
    result = _fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
        output=None,
    )

    assert result.exit_code == 0, result.output
    _assert_signed(template)


def test_fill_and_sign(tmp_path, template_stream, identity):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(with_signature_field(template_stream))
    arguments = [
        "--generate-appearance-streams",
        "fill",
        str(pdf),
        "-f",
        str(tmp_path / "data.yaml"),
        "-o",
        str(tmp_path / "output.pdf"),
        "--signature-passwords-from-stdin",
    ]
    (tmp_path / "data.yaml").write_text(
        yaml.safe_dump({"test": "Jane Roe", "check": True, "signature": str(identity)})
    )

    result = runner.invoke(
        cli_app, arguments, input=json.dumps({"signature": PASSWORD}), env=WIDE
    )

    assert result.exit_code == 0, result.output
    stream = _assert_signed(tmp_path / "output.pdf")
    assert PdfWrapper(stream).data["test"] == "Jane Roe"
    assert PdfWrapper(stream).data["check"] is True


@pytest.mark.usefixtures("no_prompt")
def test_draw_signature_never_asks(tmp_path, template, image_samples):
    image = os.path.join(image_samples, "sample_signature.png")
    expected = PdfWrapper(template.read_bytes())
    expected.widgets["signature"].draw_on_page = True
    expected.widgets["signature"].preserve_aspect_ratio = False
    expected = expected.fill({"signature": image}).read()

    result = _fill(
        tmp_path,
        template,
        {
            "signature": {
                "path": image,
                "draw_on_page": True,
                "preserve_aspect_ratio": False,
            }
        },
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "output.pdf").read_bytes() == expected


@pytest.mark.usefixtures("no_prompt")
def test_image_as_digital_id(tmp_path, template, image_samples):
    # the image is read as a digital ID, after its password is read
    image = os.path.join(image_samples, "sample_signature.png")

    result = _fill(
        tmp_path,
        template,
        {"signature": image},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": None}),
    )

    assert_cli_error(
        result,
        "Cannot parse the digital ID for signature field 'signature' as PKCS#12.",
        "enable `draw_on_page`.",
        output_path=str(tmp_path / "output.pdf"),
    )


def test_wrong_password(tmp_path, template, identity):
    wrong = "wrong-" + PASSWORD

    result = _fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": wrong}),
    )

    assert_cli_error(
        result,
        "Cannot unlock the digital ID for signature field 'signature'.",
        output_path=str(tmp_path / "output.pdf"),
    )
    assert wrong not in result.output


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (
            {"preserve_aspect_ratio": False},
            "Invalid YAML file at signature.preserve_aspect_ratio: a signature",
        ),
        (
            {"preserve_aspect_ratio": False, "draw_on_page": False},
            "Invalid YAML file at signature.preserve_aspect_ratio: a signature",
        ),
        ({"password": PASSWORD}, "Additional properties are not allowed"),
    ],
    ids=["preserve-aspect-ratio", "preserve-aspect-ratio-signing", "password"],
)
@pytest.mark.usefixtures("no_prompt")
def test_reject_entry_before_asking(tmp_path, template, identity, entry, message):
    result = _fill(tmp_path, template, {"signature": {"path": str(identity), **entry}})

    assert_cli_error(result, message, output_path=str(tmp_path / "output.pdf"))
    assert PASSWORD not in result.output


def test_reject_without_terminal(tmp_path, template, identity):
    result = _fill(tmp_path, template, {"signature": identity})

    assert_cli_error(
        result,
        "Cannot ask for the password of the digital ID of signature field",
        "--signature-passwords-from-stdin",
        output_path=str(tmp_path / "output.pdf"),
    )


@pytest.mark.parametrize(
    ("answer", "exit_code", "message"),
    # Click 8.5 prints "Aborted.", and earlier versions "Aborted!"
    [(KeyboardInterrupt(), 130, ""), (EOFError(), 1, "Aborted")],
    ids=["ctrl-c", "end-of-input"],
)
def test_cancel_password_prompt(
    tmp_path, template, identity, terminal, answer, exit_code, message
):
    _, answers = terminal
    answers.append(answer)
    before = template.read_bytes()

    result = _fill(tmp_path, template, {"signature": identity})

    assert result.exit_code == exit_code
    assert message in result.output
    assert not (tmp_path / "output.pdf").exists()
    assert template.read_bytes() == before


@pytest.mark.parametrize(
    ("stdin", "message"),
    [
        (b"\xff", "Standard input isn't UTF-8."),
        (b"not json", "Standard input must be a JSON object"),
        (b'["a"]', "Standard input must be a JSON object"),
        (b"{}", "Standard input: 'signature' is missing."),
        (
            b'{"signature": null, "other": null}',
            "Standard input: 'other' isn't a signature field to sign.",
        ),
        (
            b'{"signature": "a", "signature": "b"}',
            "Standard input: 'signature' is given more than once.",
        ),
        (
            b'{"signature": 1}',
            "the password of 'signature' isn't text or null.",
        ),
    ],
    ids=["utf-8", "json", "array", "missing", "extra", "duplicate", "number"],
)
def test_reject_passwords_from_stdin(tmp_path, template, identity, stdin, message):
    result = _fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=stdin,
    )

    assert_cli_error(result, message, output_path=str(tmp_path / "output.pdf"))
    assert "--signature-passwords-from-stdin" in result.output


@pytest.mark.parametrize(
    "stdin",
    [
        {"signature": PASSWORD, "other": PASSWORD},
        {"signature": [PASSWORD]},
    ],
    ids=["extra", "array"],
)
def test_passwords_from_stdin_hidden(tmp_path, template, identity, stdin):
    # the error names fields, never the passwords it read
    result = _fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps(stdin),
    )

    assert result.exit_code == 2
    assert PASSWORD not in result.output


def test_stdin_without_digital_ids(tmp_path, template_stream):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(template_stream)

    ok = _fill(
        tmp_path, pdf, {"test": "a"}, "--signature-passwords-from-stdin", stdin="{}"
    )
    extra = _fill(
        tmp_path,
        pdf,
        {"test": "a"},
        "--signature-passwords-from-stdin",
        stdin='{"test": "x"}',
        output="other.pdf",
    )

    assert ok.exit_code == 0, ok.output
    assert_cli_error(
        extra,
        "Standard input: 'test' isn't a signature field to sign.",
        output_path=str(tmp_path / "other.pdf"),
    )


@pytest.mark.parametrize("same", ["path", "link"])
@pytest.mark.usefixtures("no_prompt")
def test_reject_output_that_is_digital_id(tmp_path, template, identity, same):
    before = identity.read_bytes()
    output = identity
    if same == "link":
        output = tmp_path / "link.p12"
        output.symlink_to(identity)

    result = _fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
        output=output.name,
    )

    assert_cli_error(
        result,
        "The output path is the digital ID of signature field 'signature'",
    )
    assert identity.read_bytes() == before


@pytest.mark.usefixtures("no_prompt")
def test_reject_two_signature_fields_before_asking(
    tmp_path, sample_template_with_full_key, identity, unprotected
):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(sample_template_with_full_key)

    result = _fill(tmp_path, pdf, {"Signature17": identity, "Signature19": unprotected})

    assert_cli_error(
        result,
        "Cannot sign signature fields 'Signature17', 'Signature19' in one fill",
        output_path=str(tmp_path / "output.pdf"),
    )


@pytest.mark.parametrize("generate", [False, True])
def test_appearances_needed(
    tmp_path, sample_template_with_signature, identity, generate
):
    # a form that asks viewers to draw its fields can be signed only with
    # generated appearance streams, which the error names as the CLI's option
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(
        with_form_entry(sample_template_with_signature, "/NeedAppearances", True)
    )
    data = tmp_path / "data.yaml"
    data.write_text(yaml.safe_dump({"signature": str(identity)}))
    options = ["--generate-appearance-streams"] if generate else []

    result = runner.invoke(
        cli_app,
        [
            *options,
            "fill",
            str(pdf),
            "-f",
            str(data),
            "-o",
            str(tmp_path / "output.pdf"),
            "--signature-passwords-from-stdin",
        ],
        input=json.dumps({"signature": PASSWORD}),
        env=WIDE,
    )

    if generate:
        assert result.exit_code == 0, result.output
        _assert_signed(tmp_path / "output.pdf")
    else:
        assert_cli_error(
            result,
            "(/NeedAppearances)",
            "--generate-appearance-streams.",
            output_path=str(tmp_path / "output.pdf"),
        )
        assert "generate_appearance_streams=True" not in result.output
        assert "--file" not in result.output


@pytest.mark.usefixtures("no_prompt")
def test_reject_signed_pdf_before_asking(
    tmp_path, sample_template_with_signature, identity
):
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(make_signed(sample_template_with_signature))

    result = _fill(tmp_path, pdf, {"signature": identity})

    assert_cli_error(
        result, "the PDF is signed", output_path=str(tmp_path / "output.pdf")
    )
