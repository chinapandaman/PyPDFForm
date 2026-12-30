import json
from getpass import fallback_getpass

import pytest

from PyPDFForm._cli import signing
from tests.support.checks import assert_cli_error
from tests.support.cli import PASSWORD, assert_signed_file, run_fill

PROMPT = "Password for the digital ID of signature field '{key}' (Enter for none): "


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


@pytest.mark.usefixtures("no_prompt")
def test_sign_with_password_from_stdin(tmp_path, template, identity):
    result = run_fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
    )

    assert result.exit_code == 0, result.output
    assert_signed_file(tmp_path / "output.pdf")
    assert PASSWORD not in result.output


@pytest.mark.usefixtures("no_prompt")
def test_sign_without_password_from_stdin(tmp_path, template, unprotected):
    result = run_fill(
        tmp_path,
        template,
        {"signature": unprotected},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": None}),
    )

    assert result.exit_code == 0, result.output
    assert_signed_file(tmp_path / "output.pdf", "John Doe")


def test_sign_with_password_prompt(tmp_path, template, identity, terminal):
    prompts, answers = terminal
    answers.append(PASSWORD)

    result = run_fill(tmp_path, template, {"signature": identity})

    assert result.exit_code == 0, result.output
    assert prompts == [PROMPT.format(key="signature")]
    assert_signed_file(tmp_path / "output.pdf")
    assert PASSWORD not in result.output


def test_enter_means_no_password(tmp_path, template, unprotected, terminal):
    prompts, answers = terminal
    answers.append("")

    result = run_fill(tmp_path, template, {"signature": unprotected})

    assert result.exit_code == 0, result.output
    assert_signed_file(tmp_path / "output.pdf", "John Doe")


def test_wrong_password(tmp_path, template, identity):
    wrong = "wrong-" + PASSWORD

    result = run_fill(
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


def test_reject_terminal_that_shows_password(tmp_path, template, identity, monkeypatch):
    # getpass warns, then reads what is typed and may show it, when it can't
    # hide it; the warning stops the CLI before anything is read
    monkeypatch.setattr(signing, "getpass", fallback_getpass)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)

    result = run_fill(
        tmp_path, template, {"signature": identity}, stdin=f"{PASSWORD}\n"
    )

    assert_cli_error(
        result,
        "Cannot ask for the password of the digital ID of signature field "
        "'signature', since the terminal would show what is typed. Give it with "
        "--signature-passwords-from-stdin.",
        output_path=str(tmp_path / "output.pdf"),
    )
    assert "may be echoed" not in result.output


def test_reject_without_terminal(tmp_path, template, identity):
    result = run_fill(tmp_path, template, {"signature": identity})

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

    result = run_fill(tmp_path, template, {"signature": identity})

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
    result = run_fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=stdin,
    )

    assert_cli_error(
        result,
        message,
        "--signature-passwords-from-stdin",
        output_path=str(tmp_path / "output.pdf"),
    )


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
    result = run_fill(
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

    ok = run_fill(
        tmp_path, pdf, {"test": "a"}, "--signature-passwords-from-stdin", stdin="{}"
    )
    extra = run_fill(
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
