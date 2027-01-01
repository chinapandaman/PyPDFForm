"""Run `pypdfform fill` for the CLI signing tests and check what it signs."""

import os

import yaml
from typer.testing import CliRunner

from PyPDFForm._cli.root import cli_app
from tests.support.builders import get_fingerprint
from tests.support.checks import assert_signed_field

runner = CliRunner()

PASSWORD = "pässwörd-2392"
# what the CLI asks for the password of the ID of the field "key"
PROMPT = "Password for the digital ID of signature field '{key}' (Enter for none): "
# a terminal wide enough that no error message wraps
WIDE = {"COLUMNS": "250"}


def run_fill(tmp_path, pdf, data, *options, stdin=None, output="output.pdf"):
    # runs `pypdfform fill` with the data as a YAML file, whose keys keep
    # their order, since several signature fields sign in that order
    data_path = tmp_path / "data.yaml"
    data_path.write_text(
        yaml.safe_dump(
            {k: str(v) if isinstance(v, os.PathLike) else v for k, v in data.items()},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    arguments = ["fill", str(pdf), "-f", str(data_path), *options]
    if output is not None:
        arguments += ["-o", str(tmp_path / output)]
    return runner.invoke(cli_app, arguments, input=stdin, env=WIDE)


def assert_signed_file(path, signer="Jane Roe", name="signature"):
    # checks that the PDF at this path has the field with this name signed by
    # "signer", as assert_signed_field does, and returns the PDF
    with open(path, "rb") as f:
        stream = f.read()
    assert_signed_field(stream, name, get_fingerprint(signer))
    return stream
