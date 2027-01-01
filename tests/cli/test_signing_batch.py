import json
import os

import pytest
import yaml
from typer.testing import CliRunner

from PyPDFForm import Fields, PdfWrapper
from PyPDFForm._cli.root import cli_app
from tests.support.builders import (
    build_signature_form,
    get_fingerprint,
    make_digital_id,
    make_signer,
    under_parents,
)
from tests.support.checks import assert_cli_error, assert_signed_revisions
from tests.support.cli import WIDE

runner = CliRunner()

PROMPT = "Password for the digital ID of signature field '{key}' (Enter for none): "
PASSWORDS = {"Signature17": "john-pässwörd", "Signature19": "jane-pässwörd"}
SIGNERS = {"Signature17": "John Doe", "Signature19": "Jane Roe"}
# the example of #2395, in the opposite order of the page
DATA = "Signature19: jane.p12\nSignature17: john.p12\n"
REPEATED = "signature field 'Signature17' is given more than once"


@pytest.fixture
def page_5(tmp_path, sample_template_with_full_key):
    # the form of #2395, and John's and Jane's IDs, each with its password,
    # as john.p12 and jane.p12 in the current directory
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(sample_template_with_full_key)
    for key, name in (("Signature17", "john"), ("Signature19", "jane")):
        (tmp_path / f"{name}.p12").write_bytes(
            make_digital_id(
                *make_signer(SIGNERS[key]), password=PASSWORDS[key].encode()
            )
        )
    return pdf


def _fill(tmp_path, pdf, *arguments, data=None, name="data.yaml", stdin=None):
    # runs `pypdfform fill` in tmp_path with the data file's text as given,
    # or with field options when `data` is None
    if data is not None:
        (tmp_path / name).write_text(data, encoding="utf-8")
        arguments = ("-f", name, *arguments)
    return runner.invoke(
        cli_app,
        ["fill", str(pdf), "-o", "both.pdf", *arguments],
        input=stdin,
        env=WIDE,
    )


def _signers(order):
    return [(key, get_fingerprint(SIGNERS[key])) for key in order]


# Signing in the order of the data
def test_sign_both_in_file_order(tmp_path, page_5, terminal, monkeypatch):
    # the passwords are asked for in the order of the file, and the fields
    # are signed in that order
    monkeypatch.chdir(tmp_path)
    prompts, answers = terminal
    answers += [PASSWORDS["Signature19"], PASSWORDS["Signature17"]]

    result = _fill(tmp_path, page_5, data=DATA)

    assert result.exit_code == 0, result.output
    assert prompts == [PROMPT.format(key=key) for key in ("Signature19", "Signature17")]
    stream = (tmp_path / "both.pdf").read_bytes()
    assert_signed_revisions(stream, _signers(["Signature19", "Signature17"]))
    assert not any(password in result.output for password in PASSWORDS.values())


@pytest.mark.parametrize(
    ("name", "data", "options"),
    [
        ("data.yaml", DATA, []),
        (
            "data.json",
            json.dumps({"Signature19": "jane.p12", "Signature17": "john.p12"}),
            [],
        ),
        (
            "data.yaml",
            "Signature19: {path: jane.p12}\nSignature17: {path: john.p12}\n",
            [],
        ),
        (None, None, ["--Signature19", "jane.p12", "--Signature17", "john.p12"]),
    ],
    ids=["yaml", "json", "nested", "options"],
)
@pytest.mark.usefixtures("no_prompt")
def test_sign_both_with_passwords_from_stdin(
    tmp_path, page_5, monkeypatch, name, data, options
):
    # the passwords come in the page's order, the opposite of the data's,
    # and the fields are still signed in the data's order
    monkeypatch.chdir(tmp_path)

    result = _fill(
        tmp_path,
        page_5,
        "--signature-passwords-from-stdin",
        *options,
        data=data,
        name=name,
        stdin=json.dumps(PASSWORDS),
    )

    assert result.exit_code == 0, result.output
    stream = (tmp_path / "both.pdf").read_bytes()
    assert_signed_revisions(stream, _signers(["Signature19", "Signature17"]))


def test_sign_by_full_names_without_passwords(tmp_path, terminal, monkeypatch):
    # both fields are named "sign", below fields named "signature" and
    # "second", so only their full names tell them apart; Enter gives no
    # password
    monkeypatch.chdir(tmp_path)
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(
        under_parents(
            build_signature_form(
                Fields.SignatureField("second", 1, 300, 100, width=200, height=50)
            ).read(),
            ["signature", "second"],
            "sign",
        )
    )
    (tmp_path / "jane.p12").write_bytes(make_digital_id(*make_signer("Jane Roe")))
    (tmp_path / "john.p12").write_bytes(make_digital_id(*make_signer("John Doe")))
    (tmp_path / "data.yaml").write_text(
        "second.sign: john.p12\nsignature.sign: jane.p12\n", encoding="utf-8"
    )
    prompts, answers = terminal
    answers += ["", ""]

    result = runner.invoke(
        cli_app,
        [
            "--use-full-widget-name",
            "fill",
            str(pdf),
            "-f",
            "data.yaml",
            "-o",
            "both.pdf",
        ],
        env=WIDE,
    )

    assert result.exit_code == 0, result.output
    assert prompts == [
        PROMPT.format(key=key) for key in ("second.sign", "signature.sign")
    ]
    assert_signed_revisions(
        (tmp_path / "both.pdf").read_bytes(),
        [
            ("second.sign", get_fingerprint("John Doe")),
            ("signature.sign", get_fingerprint("Jane Roe")),
        ],
    )


def test_drawing_never_asks(tmp_path, image_samples, terminal, monkeypatch):
    # a drawn signature, between the two to sign, asks for no password
    monkeypatch.chdir(tmp_path)
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(
        build_signature_form(
            Fields.SignatureField("second", 1, 300, 100, width=200, height=50),
            Fields.SignatureField("third", 1, 300, 170, width=200, height=50),
        ).read()
    )
    (tmp_path / "jane.p12").write_bytes(make_digital_id(*make_signer("Jane Roe")))
    (tmp_path / "john.p12").write_bytes(make_digital_id(*make_signer("John Doe")))
    data = {
        "second": "john.p12",
        "third": {
            "path": os.path.join(image_samples, "sample_signature.png"),
            "draw_on_page": True,
        },
        "signature": "jane.p12",
    }
    prompts, answers = terminal
    answers += ["", ""]

    result = _fill(tmp_path, pdf, data=yaml.safe_dump(data, sort_keys=False))

    assert result.exit_code == 0, result.output
    assert prompts == [PROMPT.format(key=key) for key in ("second", "signature")]
    assert_signed_revisions(
        (tmp_path / "both.pdf").read_bytes(),
        [
            ("second", get_fingerprint("John Doe")),
            ("signature", get_fingerprint("Jane Roe")),
        ],
    )


# Rejected before asking
@pytest.mark.parametrize(
    ("name", "data", "options", "message"),
    [
        (
            "data.yaml",
            "Signature17: john.p12\nSignature19: jane.p12\nSignature17: jane.p12\n",
            [],
            f"Invalid YAML file: {REPEATED}.",
        ),
        (
            "data.yaml",
            (
                "Signature17: {path: x.png, draw_on_page: true}\n"
                "Signature17: {path: y.png, draw_on_page: true}\n"
            ),
            [],
            f"Invalid YAML file: {REPEATED}.",
        ),
        (
            "data.yaml",
            "<<: {Signature17: john.p12}\nSignature17: jane.p12\n",
            [],
            f"Invalid YAML file: {REPEATED}.",
        ),
        (
            "data.yaml",
            "Signature17: {path: john.p12, path: jane.p12}\n",
            [],
            (
                "Invalid YAML file: 'path' is given more than once in the entry of "
                "signature field 'Signature17'."
            ),
        ),
        (
            "data.yaml",
            "Signature17: {path: x.png, draw_on_page: true, draw_on_page: false}\n",
            [],
            (
                "Invalid YAML file: 'draw_on_page' is given more than once in the "
                "entry of signature field 'Signature17'."
            ),
        ),
        (
            "data.json",
            '{"Signature17": "john.p12", "Signature17": "jane.p12"}',
            [],
            f"Invalid JSON file: {REPEATED}.",
        ),
        (
            "data.json",
            '{"Signature17": {"path": "john.p12", "path": "jane.p12"}}',
            [],
            (
                "Invalid JSON file: 'path' is given more than once in the entry of "
                "signature field 'Signature17'."
            ),
        ),
        (
            None,
            None,
            ["--Signature17", "john.p12", "--Signature17", "jane.p12"],
            f"Invalid CLI options: {REPEATED}.",
        ),
        (
            None,
            None,
            ["--Signature17", "{path: john.p12, path: jane.p12}"],
            (
                "Invalid CLI options: 'path' is given more than once in the entry of "
                "signature field 'Signature17'."
            ),
        ),
    ],
    ids=[
        "yaml",
        "yaml-drawings",
        "yaml-merge",
        "yaml-entry",
        "yaml-entry-setting",
        "json",
        "json-entry",
        "options",
        "option-entry",
    ],
)
@pytest.mark.usefixtures("no_prompt")
def test_reject_repeated_signature_field(
    tmp_path, page_5, monkeypatch, name, data, options, message
):
    # the parser would keep the last entry, so which ID signs, or whether
    # the field is drawn, would depend on the order; nothing is read or
    # written
    monkeypatch.chdir(tmp_path)

    result = _fill(tmp_path, page_5, *options, data=data, name=name)

    assert_cli_error(result, message, output_path=str(tmp_path / "both.pdf"))


@pytest.mark.usefixtures("no_prompt")
def test_repeated_field_names_escape_line_breaks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(
        build_signature_form(
            Fields.SignatureField("line\nbreak", 1, 300, 100, width=200, height=50)
        ).read()
    )

    result = _fill(
        tmp_path,
        pdf,
        data='{"line\\nbreak": "a.p12", "line\\nbreak": "b.p12"}',
        name="data.json",
    )

    assert_cli_error(
        result,
        "Invalid JSON file: signature field 'line\\nbreak' is given more than once.",
    )


def test_other_repeated_fields_keep_last(tmp_path, page_5, terminal, monkeypatch):
    # a repeated text field keeps its last value, as before
    monkeypatch.chdir(tmp_path)
    prompts, answers = terminal
    answers += [PASSWORDS["Signature17"]]

    result = runner.invoke(
        cli_app,
        [
            "--generate-appearance-streams",
            "fill",
            str(page_5),
            "-o",
            "both.pdf",
            "--Nom Prénom P5",
            "John Doe",
            "--Nom Prénom P5",
            "Jane Roe",
            "--Signature17",
            "john.p12",
        ],
        env=WIDE,
    )

    assert result.exit_code == 0, result.output
    assert len(prompts) == 1
    stream = (tmp_path / "both.pdf").read_bytes()
    assert_signed_revisions(stream, _signers(["Signature17"]))
    assert PdfWrapper(stream).data["Nom Prénom P5"] == "Jane Roe"


@pytest.mark.parametrize(
    ("passwords", "message"),
    [
        (
            {"Signature19": PASSWORDS["Signature19"]},
            "Standard input: 'Signature17' is missing.",
        ),
        (
            {**PASSWORDS, "Nom Prénom P5": None},
            "Standard input: 'Nom Prénom P5' isn't a signature field to sign.",
        ),
    ],
    ids=["missing", "extra"],
)
@pytest.mark.usefixtures("no_prompt")
def test_reject_mismatched_passwords(tmp_path, page_5, monkeypatch, passwords, message):
    monkeypatch.chdir(tmp_path)

    result = _fill(
        tmp_path,
        page_5,
        "--signature-passwords-from-stdin",
        data=DATA,
        stdin=json.dumps(passwords),
    )

    assert_cli_error(result, message, output_path=str(tmp_path / "both.pdf"))
    assert not any(password in result.output for password in PASSWORDS.values())


@pytest.mark.usefixtures("no_prompt")
def test_second_id_fails(tmp_path, page_5, monkeypatch):
    # the second ID's password is wrong, so neither field is signed and the
    # output stays as it was; the right password signs both
    monkeypatch.chdir(tmp_path)
    (tmp_path / "both.pdf").write_bytes(b"old")

    result = _fill(
        tmp_path,
        page_5,
        "--signature-passwords-from-stdin",
        data=DATA,
        stdin=json.dumps({**PASSWORDS, "Signature17": "wrong"}),
    )

    assert_cli_error(
        result,
        "Cannot unlock the digital ID for signature field 'Signature17'. Check "
        "the ID and password.",
    )
    assert (tmp_path / "both.pdf").read_bytes() == b"old"
    assert "wrong" not in result.output
    retried = _fill(
        tmp_path,
        page_5,
        "--signature-passwords-from-stdin",
        data=DATA,
        stdin=json.dumps(PASSWORDS),
    )
    assert retried.exit_code == 0, retried.output
    assert_signed_revisions(
        (tmp_path / "both.pdf").read_bytes(),
        _signers(["Signature19", "Signature17"]),
    )


# What the parsers give otherwise
@pytest.mark.usefixtures("no_prompt")
def test_checked_data_parses_as_before(tmp_path, page_5, monkeypatch):
    # an empty file, a key that isn't a scalar and an empty option give what
    # parsing gave without looking for repeats
    monkeypatch.chdir(tmp_path)

    empty = _fill(tmp_path, page_5, data="")
    mapping_key = _fill(tmp_path, page_5, data="? [a, b]\n: c\nSignature17: x.p12\n")
    empty_option = _fill(tmp_path, page_5, "--Signature17", "")

    assert_cli_error(empty, "Invalid YAML file: the value is not of type 'object'")
    assert_cli_error(mapping_key, "Invalid YAML file: while constructing a mapping")
    assert "found unhashable key" in mapping_key.output
    assert empty_option.exit_code == 0, empty_option.output
    assert PdfWrapper(str(tmp_path / "both.pdf")).data["Signature17"] is None
