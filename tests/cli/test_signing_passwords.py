import json
from getpass import fallback_getpass

import pytest

from PyPDFForm._cli import signing
from tests.support.checks import assert_cli_error
from tests.support.cli import PASSWORD, PROMPT, assert_signed_file, run_fill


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
    _, answers = terminal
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
        "--signature-passwords-from-stdin. To draw an image, enable `draw_on_page`.",
        output_path=str(tmp_path / "output.pdf"),
    )
    assert "may be echoed" not in result.output


def test_reject_without_terminal(tmp_path, template, identity):
    result = run_fill(tmp_path, template, {"signature": identity})

    assert_cli_error(
        result,
        "Cannot ask for the password of the digital ID of signature field",
        "--signature-passwords-from-stdin. To draw an image, enable `draw_on_page`.",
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
    ("options", "stdin", "message"),
    [
        (
            (),
            None,
            "signature field 'Review\\nSignature' without a terminal.",
        ),
        (
            ("--signature-passwords-from-stdin",),
            "{}",
            "Standard input: 'Review\\nSignature' is missing.",
        ),
        (
            ("--signature-passwords-from-stdin",),
            '{"Review\\nSignature": null, "Review\\nSignature": null}',
            "Standard input: 'Review\\nSignature' is given more than once.",
        ),
        (
            ("--signature-passwords-from-stdin",),
            '{"Review\\nSignature": null, "other\\nfield": null}',
            "Standard input: 'other\\nfield' isn't a signature field to sign.",
        ),
        (
            ("--signature-passwords-from-stdin",),
            '{"Review\\nSignature": 1}',
            "the password of 'Review\\nSignature' isn't text or null.",
        ),
    ],
    ids=["no-terminal", "missing", "duplicate", "extra", "number"],
)
def test_password_errors_escape_line_breaks(
    tmp_path, line_break_template, identity, options, stdin, message
):
    # each error stays on one line, as for the other errors that name fields
    result = run_fill(
        tmp_path,
        line_break_template,
        {"Review\nSignature": identity},
        *options,
        stdin=stdin,
    )

    assert_cli_error(result, message, output_path=str(tmp_path / "output.pdf"))


def test_terminal_that_shows_password_escapes_line_breaks(
    tmp_path, line_break_template, identity, monkeypatch
):
    monkeypatch.setattr(signing, "getpass", fallback_getpass)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)

    result = run_fill(
        tmp_path,
        line_break_template,
        {"Review\nSignature": identity},
        stdin=f"{PASSWORD}\n",
    )

    assert_cli_error(
        result,
        "signature field 'Review\\nSignature', since the terminal would show",
        output_path=str(tmp_path / "output.pdf"),
    )


def test_password_prompt_escapes_line_breaks(
    tmp_path, line_break_template, identity, terminal
):
    prompts, answers = terminal
    answers.append(PASSWORD)

    result = run_fill(tmp_path, line_break_template, {"Review\nSignature": identity})

    assert result.exit_code == 0, result.output
    assert prompts == [PROMPT.format(key="Review\\nSignature")]
    assert_signed_file(tmp_path / "output.pdf", name="Review\nSignature")


def test_password_prompts_tell_look_alike_names_apart(
    tmp_path, look_alike_template, identity, terminal
):
    # a field name with a line break and one with a backslash and an "n" are
    # asked for differently, as errors name them
    prompts, answers = terminal
    answers.extend([PASSWORD, PASSWORD])

    result = run_fill(
        tmp_path,
        look_alike_template,
        {"Review\nSignature": identity, "Review\\nSignature": identity},
    )

    assert result.exit_code == 0, result.output
    assert prompts == [
        PROMPT.format(key="Review\\nSignature"),
        PROMPT.format(key="Review\\\\nSignature"),
    ]


def test_misspelled_password_key_tells_names_apart(
    tmp_path, line_break_template, identity
):
    # standard input gives the field with a line break under the name with a
    # backslash and an "n", so one is missing and the other unknown
    result = run_fill(
        tmp_path,
        line_break_template,
        {"Review\nSignature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"Review\\nSignature": PASSWORD}),
    )

    assert_cli_error(
        result,
        "Standard input: 'Review\\nSignature' is missing; "
        "'Review\\\\nSignature' isn't a signature field to sign.",
        output_path=str(tmp_path / "output.pdf"),
    )


@pytest.mark.parametrize(
    ("key", "shown"),
    [
        ("Review\nSignature", "'Review\\nSignature'"),
        ("Review\\nSignature", "'Review\\\\nSignature'"),
    ],
    ids=["line-break", "backslash"],
)
def test_library_error_tells_look_alike_names_apart(
    tmp_path, look_alike_template, key, shown
):
    # the library's error for an ID that isn't PKCS#12 names the field as
    # the CLI's own messages and prompts do
    image = tmp_path / "image.png"
    image.write_bytes(b"not a digital ID")

    result = run_fill(
        tmp_path,
        look_alike_template,
        {key: image},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({key: None}),
    )

    assert_cli_error(
        result,
        f"Cannot parse the digital ID for signature field {shown} as PKCS#12.",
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
