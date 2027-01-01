import json
import os

import pytest
import yaml
from typer.testing import CliRunner

from PyPDFForm import Fields, PdfWrapper
from PyPDFForm._cli.repeated_keys import load_yaml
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
@pytest.mark.parametrize(
    "data",
    [
        DATA,
        # resolving a merge puts its keys first
        "Signature19: jane.p12\n<<: {Signature17: john.p12}\n",
        # and the last mapping of a merged sequence first
        "<<: [{Signature19: jane.p12}, {Signature17: john.p12}]\n",
        "<<: {Signature19: jane.p12}\nSignature17: john.p12\n",
    ],
    ids=["file", "merge-after", "merged-sequence", "merge-before"],
)
def test_sign_both_in_file_order(tmp_path, page_5, terminal, monkeypatch, data):
    # the passwords are asked for in the order of the file, with the keys of
    # a merge where the merge is, and the fields are signed in that order
    monkeypatch.chdir(tmp_path)
    prompts, answers = terminal
    answers += [PASSWORDS["Signature19"], PASSWORDS["Signature17"]]

    result = _fill(tmp_path, page_5, data=data)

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
            "data.yaml",
            "<<: {Signature17: john.p12}\n<<: {Signature19: jane.p12}\n",
            [],
            (
                "Invalid YAML file: '<<' is given more than once in a mapping that "
                "merges signature field 'Signature17'; '<<' is given more than once "
                "in a mapping that merges signature field 'Signature19'."
            ),
        ),
        (
            "data.yaml",
            "Signature17: {<<: {draw_on_page: true}, <<: {path: x.png}}\n",
            [],
            (
                "Invalid YAML file: '<<' is given more than once in the entry of "
                "signature field 'Signature17'."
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
        "yaml-repeated-merge",
        "yaml-entry-repeated-merge",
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


# Merges read as written
@pytest.mark.parametrize(
    ("data", "order", "repeats"),
    [
        ("S19: j\n<<: {S17: k}\n", ["S19", "S17"], []),
        ("<<: [{S19: j}, {S17: k}]\nT: a\n", ["S19", "S17", "T"], []),
        # a key that a merge gives too is where it first is
        ("T: 1\n<<: {T: 2, S17: k}\n", ["T", "S17"], []),
        # the keys of a merge within a merge are where it is
        (
            "x: &x {T: 1}\na: &a {<<: *x, S19: j}\n<<: [*a, *x]\nS17: k\n",
            ["x", "a", "T", "S19", "S17"],
            [],
        ),
        # PyYAML 6.0.3 repeats the keys of an alias merged again, and 6.0.4
        # and later don't; either way, it is one entry
        (
            "x: &x {S17: k}\ny: &y {S19: j}\n<<: [*x, *y, *x]\n",
            ["x", "y", "S17", "S19"],
            [],
        ),
        ("&a {S17: k, <<: [*a]}", ["S17"], []),
        ("&a {<<: *a}", [], []),
        ("e: &e {path: a}\nS17: {<<: [*e, *e]}\n", ["e", "S17"], []),
        # `=`, which resolving the merges makes a string
        ("=: 1\nS17: k\n", ["=", "S17"], []),
        (
            "<<: [{S17: a}, {S17: b}]\n",
            ["S17"],
            ["signature field 'S17' is given more than once"],
        ),
        (
            "S17: {<<: [{path: a}, {path: b}]}\n",
            ["S17"],
            ["'path' is given more than once in the entry of signature field 'S17'"],
        ),
    ],
)
def test_merges_read_as_written(data, order, repeats):
    # the values are PyYAML's, in the order the YAML gives them, and the
    # repeats don't depend on PyYAML's version
    loaded, found = load_yaml(data, {"S17", "S19"})

    assert loaded == yaml.safe_load(data)
    assert list(loaded) == order
    assert found == repeats


MERGES = "'<<' is given more than once in a mapping that merges signature field '{}'"
ENTRY_MERGES = "'<<' is given more than once in the entry of signature field '{}'"


@pytest.mark.parametrize(
    ("data", "key", "repeats"),
    [
        (
            "<<: {S17: john.p12}\n<<: {S19: jane.p12}\n",
            None,
            [MERGES.format("S17"), MERGES.format("S19")],
        ),
        # a field in the last merge, which every version keeps, counts too
        ("<<: {T: 1}\n<<: {S17: k}\n", None, [MERGES.format("S17")]),
        # in a mapping that the data merges
        ("a: &a {<<: {S17: k}, <<: {T: 1}}\n<<: *a\n", None, [MERGES.format("S17")]),
        ("<<: {<<: {<<: {S19: j}}, <<: {T: 1}}\n", None, [MERGES.format("S19")]),
        ("&a {<<: *a, <<: {S17: k}}\n", None, [MERGES.format("S17")]),
        # in a signature field's entry, and in one that it merges
        (
            "S17: {<<: {draw_on_page: true}, <<: {path: a.png}}\n",
            None,
            [ENTRY_MERGES.format("S17")],
        ),
        (
            "<<: {S17: {<<: {<<: {path: a}, <<: {draw_on_page: true}}}}\n",
            None,
            [ENTRY_MERGES.format("S17")],
        ),
        (
            "{<<: {path: a}, <<: {draw_on_page: true}}",
            "S17",
            [ENTRY_MERGES.format("S17")],
        ),
        # merges that give no signature field, or aren't in the entry of one
        ("<<: {T: 1}\n<<: {U: 2}\nS17: k\n", None, []),
        ("&a {<<: *a, <<: {T: 1}}\n", None, []),
        ("T: {<<: {a: 1}, <<: {b: 2}}\nS17: k\n", None, []),
        ("{<<: {path: a}, <<: {draw_on_page: true}}", "T", []),
    ],
)
def test_repeated_merges(data, key, repeats):
    # PyYAML 6.0.3 resolves every merge of a mapping, and 6.0.4 and later
    # only the last, so a mapping that merges a signature field, or is in the
    # entry of one, can give `<<` only once, on every version
    assert load_yaml(data, {"S17", "S19"}, key)[1] == repeats


@pytest.mark.usefixtures("no_prompt")
def test_sign_alias_merged_again(tmp_path, page_5, monkeypatch):
    # a mapping merged twice gives its signature field once
    monkeypatch.chdir(tmp_path)

    result = _fill(
        tmp_path,
        page_5,
        "--signature-passwords-from-stdin",
        data=(
            "Signature19: {<<: [&jane {path: jane.p12}, *jane]}\n"
            "<<: [&john {Signature17: john.p12}, *john]\n"
        ),
        stdin=json.dumps(PASSWORDS),
    )

    assert result.exit_code == 0, result.output
    stream = (tmp_path / "both.pdf").read_bytes()
    assert_signed_revisions(stream, _signers(["Signature19", "Signature17"]))


# What the parsers give otherwise
@pytest.mark.parametrize(
    ("data", "options", "message"),
    [
        ("!!set {}\n", [], "Invalid YAML file: the value is not of type 'object'"),
        (
            "!!set {Signature17: null}\n",
            [],
            "Invalid YAML file: the value is not of type 'object'",
        ),
        (
            "Signature17: !!set {path: null, path: null}\n",
            [],
            (
                "Invalid YAML file at Signature17: the value is not of type "
                "'string', 'null', 'object'"
            ),
        ),
        (
            None,
            ["--Signature17", "!!set {path: null, path: null}"],
            (
                "Invalid CLI options at Signature17: the value is not of type "
                "'string', 'null', 'object'"
            ),
        ),
    ],
    ids=["empty-set", "set", "entry-set", "option-set"],
)
@pytest.mark.usefixtures("no_prompt")
def test_sets_left_to_validation(tmp_path, page_5, monkeypatch, data, options, message):
    # a set is a mapping node too, but constructs a set, which validation
    # rejects as it is; the fill writes to the input, which stays as it was
    monkeypatch.chdir(tmp_path)
    before = page_5.read_bytes()
    if data is not None:
        (tmp_path / "data.yaml").write_text(data, encoding="utf-8")
        options = ["-f", "data.yaml"]

    result = runner.invoke(cli_app, ["fill", str(page_5), *options], env=WIDE)

    assert_cli_error(result, message)
    assert page_5.read_bytes() == before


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
