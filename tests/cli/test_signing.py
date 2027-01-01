import json
import os
import threading
import warnings
from contextlib import contextmanager
from io import BytesIO

import pytest
import yaml
from cryptography.utils import CryptographyDeprecationWarning
from pypdf import PdfReader
from typer.testing import CliRunner

from PyPDFForm import PdfWrapper
from PyPDFForm._cli import signing
from PyPDFForm._cli.root import cli_app
from PyPDFForm._lib.backends.pypdf import byte_range
from tests.support.builders import (
    get_certificate_fingerprint,
    make_digital_id,
    make_signed,
    make_signer,
    put_under_outer,
    with_encryption,
    with_form_entry,
    with_serial_number,
    with_signature_field,
)
from tests.support.checks import assert_cli_error, assert_signed_field
from tests.support.cli import PASSWORD, WIDE, assert_signed_file, run_fill

runner = CliRunner()

NO_TERMINAL = (
    "Cannot ask for the password of the digital ID of signature field "
    "'signature' without a terminal."
)

requires_fifo = pytest.mark.skipif(
    not hasattr(os, "mkfifo"), reason="requires named pipes"
)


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


@pytest.mark.usefixtures("no_prompt")
def test_sign_with_nested_entry(tmp_path, template, identity):
    result = run_fill(
        tmp_path,
        template,
        {"signature": {"path": str(identity)}},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
    )

    assert result.exit_code == 0, result.output
    assert_signed_file(tmp_path / "output.pdf")


def test_sign_in_place(tmp_path, template, identity):
    result = run_fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
        output=None,
    )

    assert result.exit_code == 0, result.output
    assert_signed_file(template)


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
    stream = assert_signed_file(tmp_path / "output.pdf")
    assert PdfWrapper(stream).data["test"] == "Jane Roe"
    assert PdfWrapper(stream).data["check"] is True


@pytest.mark.parametrize("preserve_aspect_ratio", [False, True])
@pytest.mark.usefixtures("no_prompt")
def test_draw_signature_never_asks(
    tmp_path, template, image_samples, preserve_aspect_ratio
):
    image = os.path.join(image_samples, "sample_signature.png")
    expected = PdfWrapper(template.read_bytes())
    expected.widgets["signature"].draw_on_page = True
    expected.widgets["signature"].preserve_aspect_ratio = preserve_aspect_ratio
    expected = expected.fill({"signature": image}).read()

    result = run_fill(
        tmp_path,
        template,
        {
            "signature": {
                "path": image,
                "draw_on_page": True,
                "preserve_aspect_ratio": preserve_aspect_ratio,
            }
        },
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "output.pdf").read_bytes() == expected


def _nonpositive_serial_number(field):
    # the CLI's warning about a nonpositive serial number for this field
    return (
        f"Warning: a certificate in the digital ID for signature field '{field}' "
        "has a serial number that isn't positive, which RFC 5280 doesn't allow. "
        "A later version of cryptography may reject the ID.\n"
    )


@pytest.mark.parametrize(
    ("field", "in_signer", "stderr"),
    [
        pytest.param(
            "signature", True, _nonpositive_serial_number("signature"), id="signer"
        ),
        pytest.param(
            "signature", False, _nonpositive_serial_number("signature"), id="other"
        ),
        pytest.param(
            "Review\nSignature",
            True,
            _nonpositive_serial_number("Review\\nSignature"),
            id="line-break",
        ),
        pytest.param(
            "signature",
            True,
            "",
            marks=pytest.mark.filterwarnings("ignore:Parsed a serial number"),
            id="ignored",
        ),
    ],
)
@pytest.mark.usefixtures("no_prompt")
def test_nonpositive_serial_number(tmp_path, template_stream, field, in_signer, stderr):
    # cryptography warns, when it loads a certificate with one, that a later
    # version may reject it, as for some IDs Adobe Acrobat creates; the
    # certificate can be the signer's or another in the ID. The CLI says so
    # in one line, with line breaks escaped, instead of showing its own
    # source, unless a filter hides the warning, and signs
    key, certificate = make_signer("Jane Roe")
    others = ()
    if in_signer:
        certificate = with_serial_number(certificate, key, -12345)
    else:
        other_key, other = make_signer("John Doe")
        others = (with_serial_number(other, other_key, -12345),)
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(with_signature_field(template_stream, name=field))
    identity = tmp_path / "signer.p12"
    identity.write_bytes(make_digital_id(key, certificate, others))

    result = run_fill(
        tmp_path,
        pdf,
        {field: identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({field: None}),
    )

    assert result.exit_code == 0, result.output
    assert result.stderr == stderr
    assert_signed_field(
        (tmp_path / "output.pdf").read_bytes(),
        field,
        get_certificate_fingerprint(certificate),
    )


def test_serial_number_warning_tells_names_apart(capsys):
    # the warning lists the fields, so one named "a', 'b" reads unlike "a" and
    # "b", as the warnings for a fill of each show
    shown = []
    for keys in (["a", "b"], ["a', 'b"]):
        with signing.serial_number_warnings(keys):
            warnings.warn(
                "Parsed a serial number which wasn't positive",
                CryptographyDeprecationWarning,
                stacklevel=1,
            )
        shown.append(capsys.readouterr().err)

    assert "for signature field 'a', 'b' has a serial number" in shown[0]
    assert "for signature field \"a', 'b\" has a serial number" in shown[1]


def test_other_warnings_pass_through():
    with (
        pytest.warns(UserWarning, match="^other$"),
        signing.serial_number_warnings(["signature"]),
    ):
        warnings.warn("other", UserWarning, stacklevel=1)


@pytest.mark.parametrize(
    ("pdf", "key", "shown"),
    [
        ("template", "signature", "signature"),
        ("look_alike_template", "Review\nSignature", "Review\\nSignature"),
        ("look_alike_template", "Review\\nSignature", "Review\\\\nSignature"),
    ],
    ids=["plain", "line-break", "backslash"],
)
@pytest.mark.usefixtures("no_prompt")
def test_image_as_digital_id(request, tmp_path, image_samples, pdf, key, shown):
    # the image is read as a digital ID, after its password is read; the
    # library's error names the field as the CLI's own messages do
    image = os.path.join(image_samples, "sample_signature.png")

    result = run_fill(
        tmp_path,
        request.getfixturevalue(pdf),
        {key: image},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({key: None}),
    )

    assert_cli_error(
        result,
        f"Cannot parse the digital ID for signature field '{shown}' as PKCS#12.",
        "enable `draw_on_page`.",
        output_path=str(tmp_path / "output.pdf"),
    )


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
    result = run_fill(
        tmp_path, template, {"signature": {"path": str(identity), **entry}}
    )

    assert_cli_error(result, message, output_path=str(tmp_path / "output.pdf"))
    assert PASSWORD not in result.output


@pytest.mark.parametrize(
    ("entry", "output", "message"),
    [
        (
            {"path": "signer.p12", "preserve_aspect_ratio": False},
            "output.pdf",
            (
                "Invalid YAML file at Review\\nSignature.preserve_aspect_ratio: a "
                "signature field takes it only with draw_on_page: true"
            ),
        ),
        (
            "missing.p12",
            "output.pdf",
            "Signature field 'Review\\nSignature': [Errno 2]",
        ),
        (
            "signer.p12",
            "signer.p12",
            "The output path is the digital ID of signature field 'Review\\nSignature'",
        ),
    ],
    ids=["preserve-aspect-ratio", "unreadable-id", "output-is-id"],
)
@pytest.mark.usefixtures("no_prompt")
def test_signing_errors_escape_line_breaks(
    tmp_path, look_alike_template, identity, monkeypatch, entry, output, message
):
    # each error stays on one line, as for the other errors that name fields;
    # ID paths are relative to the current directory
    monkeypatch.chdir(tmp_path)
    before = identity.read_bytes()

    result = run_fill(
        tmp_path,
        look_alike_template,
        {"Review\nSignature": entry},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"Review\nSignature": PASSWORD}),
        output=output,
    )

    assert_cli_error(result, message)
    assert identity.read_bytes() == before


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
    result = run_fill(tmp_path, template, {"signature": entry})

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
    result = run_fill(
        tmp_path, template, {"signature": tmp_path / name}, *options, stdin=b"\xff"
    )

    assert_cli_error(
        result,
        f"Invalid value for --file: Signature field 'signature': {message}",
        output_path=str(tmp_path / "output.pdf"),
    )
    assert "Standard input" not in result.output


@requires_fifo
@pytest.mark.parametrize(
    ("unlink", "output"),
    [(False, "new"), (True, "in-place"), (True, "existing")],
    ids=["kept", "removed-in-place", "removed-existing"],
)
@pytest.mark.usefixtures("no_prompt")
def test_sign_with_id_from_named_pipe(tmp_path, template, identity, unlink, output):
    # the ID is read once, so what writes it to the pipe writes it once; a
    # writer that removes the pipe's name once it is open leaves an output
    # path that exists, which is compared with the open ID, not its name
    pipe = tmp_path / "pipe.p12"
    written = template if output == "in-place" else tmp_path / "output.pdf"
    if output == "existing":
        written.write_bytes(b"replaced by the signed PDF")
    with _piped(pipe, identity.read_bytes(), unlink=unlink) as waits:
        result = run_fill(
            tmp_path,
            template,
            {"signature": pipe},
            "--signature-passwords-from-stdin",
            stdin=json.dumps({"signature": PASSWORD}),
            output=None if output == "in-place" else "output.pdf",
        )

    assert result.exit_code == 0, result.output
    assert not waits
    assert pipe.exists() is not unlink
    assert_signed_file(written)


@requires_fifo
def test_reject_without_terminal_before_reading_id(tmp_path, template):
    # nothing writes to the pipe, so reading it would wait
    pipe = tmp_path / "pipe.p12"
    with _piped(pipe) as waits:
        result = run_fill(tmp_path, template, {"signature": pipe})

    assert_cli_error(result, NO_TERMINAL, output_path=str(tmp_path / "output.pdf"))
    assert not waits


@pytest.mark.parametrize("same", ["path", "link"])
@pytest.mark.usefixtures("no_prompt")
def test_reject_output_that_is_digital_id(tmp_path, template, identity, same):
    before = identity.read_bytes()
    output = identity
    if same == "link":
        output = tmp_path / "link.p12"
        output.symlink_to(identity)

    result = run_fill(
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
    # "~" isn't expanded, as for images, so the ID that is read, which the
    # output path is compared with, is in a directory called "~"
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

    replace = run_fill(
        tmp_path,
        template,
        {"signature": "~/signer.p12"},
        *options,
        stdin=stdin,
        output="~/signer.p12",
    )
    sign = run_fill(
        tmp_path, template, {"signature": "~/signer.p12"}, *options, stdin=stdin
    )

    assert_cli_error(
        replace,
        "The output path is the digital ID of signature field 'signature'",
    )
    assert identity.read_bytes() == before
    assert sign.exit_code == 0, sign.output
    assert_signed_file(tmp_path / "output.pdf", signer="John Doe")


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
        assert_signed_file(tmp_path / "output.pdf")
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

    result = run_fill(tmp_path, pdf, {"signature": identity})

    assert_cli_error(
        result, "the PDF is signed", output_path=str(tmp_path / "output.pdf")
    )


@pytest.mark.usefixtures("no_prompt")
def test_reject_encrypted_pdf_before_asking(
    tmp_path, sample_template_with_signature, identity
):
    # PyPDFForm can't sign an encrypted PDF, which is the PDF's content, not
    # the command's, so the command exits with status 1
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(with_encryption(sample_template_with_signature))

    result = run_fill(tmp_path, pdf, {"signature": identity})

    assert_cli_error(
        result,
        "Error: Cannot sign signature field 'signature': the PDF is encrypted.",
        output_path=str(tmp_path / "output.pdf"),
        exit_code=1,
    )


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("destination", "Error: Cannot write the PDF: "),
        (
            "signing",
            (
                "Error: Cannot sign the PDF: it is too large for the numbers of "
                "its /ByteRange."
            ),
        ),
    ],
)
def test_output_error_while_signing(
    tmp_path, template, identity, monkeypatch, failure, message
):
    # the signed PDF can't be written to a directory that doesn't exist, or
    # signing it fails, as for a PDF too large for its /ByteRange; the
    # command exits with status 1 and writes nothing
    before = template.read_bytes()
    output = os.path.join("missing", "output.pdf")
    if failure == "signing":
        output = "output.pdf"
        monkeypatch.setattr(byte_range, "_DIGITS", 3)

    result = run_fill(
        tmp_path,
        template,
        {"signature": identity},
        "--signature-passwords-from-stdin",
        stdin=json.dumps({"signature": PASSWORD}),
        output=output,
    )

    assert_cli_error(result, message, output_path=str(tmp_path / output), exit_code=1)
    assert template.read_bytes() == before
    assert PASSWORD not in result.output


@pytest.mark.usefixtures("no_prompt")
def test_data_file_takes_precedence(tmp_path, template, identity, unprotected):
    # field options alone give the signature field's digital ID, and with a
    # data file they are left out, so the data file's ID signs
    options = ["--signature", str(unprotected), "--signature-passwords-from-stdin"]

    alone = runner.invoke(
        cli_app,
        ["fill", str(template), *options, "-o", str(tmp_path / "alone.pdf")],
        input=json.dumps({"signature": None}),
        env=WIDE,
    )
    both = run_fill(
        tmp_path,
        template,
        {"signature": identity},
        *options,
        stdin=json.dumps({"signature": PASSWORD}),
    )

    assert alone.exit_code == 0, alone.output
    assert_signed_file(tmp_path / "alone.pdf", "John Doe")
    assert both.exit_code == 0, both.output
    assert_signed_file(tmp_path / "output.pdf")


@pytest.mark.usefixtures("no_prompt")
def test_sign_and_draw_with_full_names(
    tmp_path, sample_template_with_signature, identity, image_samples
):
    # with full names, the data and the passwords name the signature fields
    # by them, and a nested entry draws the image of one of them
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(
        put_under_outer(
            with_signature_field(sample_template_with_signature, "drawn"),
            ["signature", "drawn"],
            {},
        )
    )
    image = os.path.join(image_samples, "sample_signature.png")
    data = tmp_path / "data.yaml"
    data.write_text(
        yaml.safe_dump(
            {
                "outer.signature": str(identity),
                "outer.drawn": {"path": image, "draw_on_page": True},
            }
        )
    )

    result = runner.invoke(
        cli_app,
        [
            "--use-full-widget-name",
            "fill",
            str(pdf),
            "-f",
            str(data),
            "-o",
            str(tmp_path / "output.pdf"),
            "--signature-passwords-from-stdin",
        ],
        input=json.dumps({"outer.signature": PASSWORD}),
        env=WIDE,
    )

    assert result.exit_code == 0, result.output
    stream = assert_signed_file(tmp_path / "output.pdf", name="outer.signature")
    assert list(PdfWrapper(stream, use_full_widget_name=True).widgets) == [
        "outer.signature"
    ]
    assert len(PdfReader(BytesIO(stream)).pages[0].images) == 1
