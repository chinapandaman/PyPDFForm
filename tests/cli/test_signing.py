import json
import os
import threading
from contextlib import contextmanager
from getpass import fallback_getpass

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

requires_fifo = pytest.mark.skipif(
    not hasattr(os, "mkfifo"), reason="requires named pipes"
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


@contextmanager
def _piped(pipe, data=None, *, unlink=False):
    # makes a named pipe, to which the data is written once if given, first
    # removing the pipe's name if `unlink`; if the command still waits to open
    # the pipe after 10 seconds, its other end is opened without data, so the
    # command reads nothing instead of hanging; yields the list of those times
    os.mkfifo(pipe)
    done = threading.Event()
    waits = []

    def write():
        with open(pipe, "wb") as end:
            if unlink:
                os.unlink(pipe)
            end.write(data)

    def unblock():
        if done.wait(10):
            return
        while not done.wait(0.1):
            try:
                os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                # nothing waits to read it
                continue
            waits.append(pipe)

    threads = [threading.Thread(target=unblock, daemon=True)]
    if data is not None:
        threads.append(threading.Thread(target=write, daemon=True))
    for thread in threads:
        thread.start()
    try:
        yield waits
    finally:
        done.set()
        # lets a write that nothing read finish; a writer that removed the
        # pipe's name had a reader already
        reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK) if pipe.exists() else None
        try:
            for thread in threads:
                thread.join()
        finally:
            if reader is not None:
                os.close(reader)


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


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (
            {"password": PASSWORD},
            (
                "Invalid YAML file at signature: 'path' is a required property; "
                "Additional properties are not allowed ('password' was unexpected)"
            ),
        ),
        (
            {"path": "signer.p12", "password": PASSWORD},
            (
                "Invalid YAML file at signature: Additional properties are not "
                "allowed ('password' was unexpected)"
            ),
        ),
        (
            {"path": "signer.p12", "draw_on_page": PASSWORD},
            (
                "Invalid YAML file at signature.draw_on_page: the value is not of "
                "type 'boolean'"
            ),
        ),
        (
            [PASSWORD],
            (
                "Invalid YAML file at signature: the value is not of type 'string', "
                "'null', 'object'"
            ),
        ),
    ],
    ids=["missing-path", "extra", "setting", "array"],
)
@pytest.mark.usefixtures("no_prompt")
def test_rejected_entry_hides_values(tmp_path, template, entry, message):
    # the schema's error would show the entry, with a password given in it
    # by mistake, so it names only the property
    result = _fill(tmp_path, template, {"signature": entry})

    assert_cli_error(result, message, output_path=str(tmp_path / "output.pdf"))
    assert PASSWORD not in result.output


@pytest.mark.usefixtures("no_prompt")
def test_rejected_options_hide_values(tmp_path, template):
    output = tmp_path / "output.pdf"

    result = runner.invoke(
        cli_app,
        ["fill", str(template), "--signature", f"{{password: {PASSWORD}}}"]
        + ["-o", str(output)],
        env=WIDE,
    )

    assert_cli_error(
        result,
        "Invalid CLI options at signature: 'path' is a required property",
        "form field options",
        output_path=str(output),
    )
    assert PASSWORD not in result.output


@pytest.mark.usefixtures("no_prompt")
def test_rejected_data_hides_values(tmp_path, template):
    # the whole data, which isn't an object, holds the signature's entry
    data = tmp_path / "data.yaml"
    data.write_text(yaml.safe_dump([{"signature": {"password": PASSWORD}}]))
    output = tmp_path / "output.pdf"

    result = runner.invoke(
        cli_app, ["fill", str(template), "-f", str(data), "-o", str(output)], env=WIDE
    )

    assert_cli_error(
        result,
        "Invalid YAML file: the value is not of type 'object'",
        output_path=str(output),
    )
    assert PASSWORD not in result.output


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("missing.p12", "[Errno 2] No such file or directory"),
        # a path that can't name a file; the words after "null" vary by platform
        ("signer\0.p12", "embedded null"),
    ],
    ids=["missing", "null"],
)
@pytest.mark.parametrize(
    "options", [(), ("--signature-passwords-from-stdin",)], ids=["prompt", "stdin"]
)
@pytest.mark.usefixtures("no_prompt")
def test_reject_unreadable_id_before_asking(tmp_path, template, options, name, message):
    # standard input isn't JSON, so reading it first would fail differently
    result = _fill(
        tmp_path, template, {"signature": tmp_path / name}, *options, stdin=b"\xff"
    )

    assert_cli_error(
        result,
        f"Invalid value for --file: Signature field 'signature': {message}",
        output_path=str(tmp_path / "output.pdf"),
    )
    assert "Standard input" not in result.output


@requires_fifo
@pytest.mark.usefixtures("no_prompt")
def test_sign_with_id_from_named_pipe(tmp_path, template, identity):
    # the ID is read once, so what writes it to the pipe writes it once
    pipe = tmp_path / "pipe.p12"
    with _piped(pipe, identity.read_bytes()) as waits:
        result = _fill(
            tmp_path,
            template,
            {"signature": pipe},
            "--signature-passwords-from-stdin",
            stdin=json.dumps({"signature": PASSWORD}),
        )

    assert result.exit_code == 0, result.output
    assert not waits
    _assert_signed(tmp_path / "output.pdf")


@requires_fifo
@pytest.mark.parametrize("output", [None, "output.pdf"], ids=["in-place", "existing"])
@pytest.mark.usefixtures("no_prompt")
def test_sign_with_id_from_removed_named_pipe(tmp_path, template, identity, output):
    # the writer removes the pipe's name once it is open, so the output path,
    # which exists, is compared with the open ID, not with the ID's name
    pipe = tmp_path / "pipe.p12"
    written = template if output is None else tmp_path / output
    if output is not None:
        written.write_bytes(b"replaced by the signed PDF")
    with _piped(pipe, identity.read_bytes(), unlink=True) as waits:
        result = _fill(
            tmp_path,
            template,
            {"signature": pipe},
            "--signature-passwords-from-stdin",
            stdin=json.dumps({"signature": PASSWORD}),
            output=output,
        )

    assert result.exit_code == 0, result.output
    assert not waits
    assert not pipe.exists()
    _assert_signed(written)


@requires_fifo
def test_reject_without_terminal_before_reading_id(tmp_path, template):
    # nothing writes to the pipe, so reading it would wait
    pipe = tmp_path / "pipe.p12"
    with _piped(pipe) as waits:
        result = _fill(tmp_path, template, {"signature": pipe})

    assert_cli_error(result, NO_TERMINAL, output_path=str(tmp_path / "output.pdf"))
    assert not waits


def test_reject_terminal_that_shows_password(tmp_path, template, identity, monkeypatch):
    # getpass warns, then reads what is typed and may show it, when it can't
    # hide it; the warning stops the CLI before anything is read
    monkeypatch.setattr(signing, "getpass", fallback_getpass)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)

    result = _fill(tmp_path, template, {"signature": identity}, stdin=f"{PASSWORD}\n")

    assert_cli_error(
        result,
        "Cannot ask for the password of the digital ID of signature field "
        "'signature', since the terminal would show what is typed. Give it with "
        "--signature-passwords-from-stdin.",
        output_path=str(tmp_path / "output.pdf"),
    )
    assert "may be echoed" not in result.output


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
def test_tilde_names_a_directory(tmp_path, template, monkeypatch):
    # "~" isn't expanded, as for images, so the check of the output path and
    # the fill read the same ID, in a directory called "~"
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "~").mkdir()
    identity = tmp_path / "~" / "signer.p12"
    identity.write_bytes(make_digital_id(*make_signer("John Doe")))
    before = identity.read_bytes()
    options = ("--signature-passwords-from-stdin",)
    stdin = json.dumps({"signature": None})

    replace = _fill(
        tmp_path,
        template,
        {"signature": "~/signer.p12"},
        *options,
        stdin=stdin,
        output="~/signer.p12",
    )
    sign = _fill(
        tmp_path, template, {"signature": "~/signer.p12"}, *options, stdin=stdin
    )

    assert_cli_error(
        replace,
        "The output path is the digital ID of signature field 'signature'",
    )
    assert identity.read_bytes() == before
    assert sign.exit_code == 0, sign.output
    _assert_signed(tmp_path / "output.pdf", signer="John Doe")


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
