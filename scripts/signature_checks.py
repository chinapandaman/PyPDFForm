"""Check digital signatures with the tests' checks, pdfsig and OpenSSL.

scripts/viewer_signatures.py uses these for `make viewers`. Each signed PDF
must pass the tests' checks, which verify the CMS with pyHanko, Poppler's
`pdfsig -nocert` and OpenSSL's `cms -verify -noverify`, none of which trusts
the signer's certificate. A changed byte that the signature covers must fail
all three. The CLI runs here read passwords from standard input, and nothing
here prints a password. See docs/dev_test.md.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import NamedTuple

import pikepdf
import yaml
from asn1crypto import cms
from reportlab.pdfbase.pdfmetrics import stringWidth

from PyPDFForm import CacheControl, DigitalSignature, PdfWrapper
from scripts.viewers import MODES
from tests.support.checks import (
    assert_ready_to_sign,
    assert_signature_widget,
    assert_signed_field,
    get_full_name,
)

FIELD = "signature"
# the encoding of the appearance's text, WinAnsiEncoding as Python names it
WIN_ANSI = "cp1252"
# a terminal wide enough that no CLI error wraps
WIDE = {**os.environ, "COLUMNS": "250"}


def quiet_pyhanko():
    """Stop pyHanko logging a traceback for each self-signed certificate.

    The checks give pyHanko no certificates to trust, so it can't trust any
    signer. Their assertions report each failure that matters.
    """
    logging.getLogger("pyhanko").setLevel(logging.ERROR)


def find_openssl():
    """Return the OpenSSL 3 command: PYPDFFORM_OPENSSL, or openssl on the path."""
    hint = (
        "Install OpenSSL 3 to run make viewers, or set PYPDFFORM_OPENSSL to its "
        "openssl command, such as $(brew --prefix openssl@3)/bin/openssl on macOS, "
        "whose own openssl is LibreSSL."
    )
    command = os.environ.get("PYPDFFORM_OPENSSL") or shutil.which("openssl")
    if command is None:
        raise SystemExit(hint)
    try:
        version = subprocess.run(
            [command, "version"], capture_output=True, text=True, check=False
        ).stdout.strip()
    except OSError as error:
        msg = f"Can't run {command}. {hint}"
        raise SystemExit(msg) from error
    match = re.match(r"OpenSSL (\d+)\.", version)
    if match is None or int(match[1]) < 3:
        msg = f"{command} is {version or 'not OpenSSL'}. {hint}"
        raise SystemExit(msg)
    print(version)
    return command


@dataclass(frozen=True)
class Signer:
    """A disposable digital ID, saved in a temporary directory."""

    name: str
    path: Path
    fingerprint: str
    # None for an ID without a password
    password: str | None = field(default=None, repr=False)

    def identity(self):
        """The ID as the Python examples give it to fill()."""
        if self.password is None:
            return str(self.path)
        return DigitalSignature(str(self.path), password=self.password)


class Signed(NamedTuple):
    """A signed PDF, the same PDF unsigned, and who signed which field."""

    label: str
    stream: bytes
    # what assert_signature_widget compares the signed PDF with: the same
    # call without the signature
    template: bytes
    fingerprint: str
    # the common name the appearance shows, or None for Acrobat's appearance
    name: str | None
    page: int = 1
    field: str = FIELD
    # whether assert_signature_widget can check it, which needs the catalog
    # to list exactly the widgets on the pages
    structure: bool = True
    # whether the CMS must hold the signing time, as PyPDFForm's signatures
    # do; Acrobat's has none, and pdfsig shows its /M instead
    signing_time: bool = True


def unsigned(source, values=None, **options):
    """What filling the values without signing gives."""
    pdf = PdfWrapper(Path(source).read_bytes(), **options)
    return (pdf.fill(values) if values else pdf).read()


def find_widget(pdf, name):
    """The one widget of the field with this fully qualified name, and its page."""
    found = [
        (number, annotation)
        for number, page in enumerate(pdf.pages, 1)
        for annotation in page.get("/Annots", [])
        if get_full_name(annotation) == name
    ]
    assert len(found) == 1, f"{len(found)} widgets of {name}"
    return found[0]


def inherited(node, key):
    """The entry of a widget or of the field it belongs to."""
    while node is not None:
        if key in node:
            return node[key]
        node = node.get("/Parent")
    return None


def read_pdf_date(text):
    """Turn a PDF date with a time zone, D:YYYYMMDDHHmmSS+HH'mm', into a datetime."""
    match = re.fullmatch(r"D:(\d{14})([+-])(\d{2})'(\d{2})'?", text)
    assert match is not None, f"{text} isn't a full PDF date with a time zone"
    offset = timedelta(hours=int(match[3]), minutes=int(match[4]))
    zone = timezone(-offset if match[2] == "-" else offset)
    return datetime.strptime(match[1], "%Y%m%d%H%M%S").replace(tzinfo=zone)


def der_length(contents):
    """The length of the DER sequence that the bytes start with."""
    assert contents[:1] == b"\x30", "the signature doesn't hold a DER sequence"
    if contents[1] < 0x80:
        return 2 + contents[1]
    count = contents[1] & 0x7F
    return 2 + count + int.from_bytes(contents[2 : 2 + count], "big")


class Signature(NamedTuple):
    """What a field's signature dictionary holds."""

    byte_range: list[int]
    der: bytes
    # /M, or None
    when: datetime | None
    # the signing-time attribute of the CMS, or None
    signed_at: datetime | None
    # the widget's annotation flags, such as 132 for Print and Locked
    flags: int


def read_signature(stream, name):
    """Read the signature of the field with this name, without checking it."""
    with pikepdf.open(BytesIO(stream)) as pdf:
        _, widget = find_widget(pdf, name)
        value = inherited(widget, "/V")
        assert isinstance(value, pikepdf.Dictionary), f"{name} has no signature"
        byte_range = [int(each) for each in value.ByteRange]
        contents = bytes(value.Contents)
        when = read_pdf_date(str(value.M)) if "/M" in value else None
        flags = int(widget.get("/F", 0))
    der = contents[: der_length(contents)]
    attributes = cms.ContentInfo.load(der)["content"]["signer_infos"][0]["signed_attrs"]
    times = [
        each["values"][0].native
        for each in attributes
        if each["type"].native == "signing_time"
    ]
    return Signature(byte_range, der, when, times[0] if times else None, flags)


def describe_text(stream, name):
    """Describe the text of the appearance of the field with this name.

    Return its lines, its font size, the width of its widest line and how
    far it reaches past the clip, in points, 0 when it fits.
    """
    with pikepdf.open(BytesIO(stream)) as pdf:
        _, widget = find_widget(pdf, name)
        instructions = pikepdf.parse_content_stream(widget.AP.N)
    lines, size, clip, start, rectangle = [], None, None, None, None
    for operands, operator in instructions:
        operator = str(operator)
        if operator == "re":
            rectangle = [float(each) for each in operands]
        elif operator == "W" and clip is None:
            clip = rectangle
        elif operator == "Tf":
            size = float(operands[1])
        elif operator == "Td" and start is None:
            start = float(operands[0])
        elif operator in ("Tj", "'"):
            lines.append(bytes(operands[-1]).decode(WIN_ANSI))
    assert lines, f"the appearance of {name} shows no text"
    assert size is not None, f"the appearance of {name} sets no font size"
    assert clip is not None, f"the appearance of {name} doesn't clip its text"
    assert start is not None, f"the appearance of {name} doesn't place its text"
    widest = max(stringWidth(each, "Helvetica", size) for each in lines)
    left, width = clip[0], clip[2]
    # each line is placed at the same start, so the widest reaches farthest
    beyond = max(0.0, left - start, start + widest - (left + width))
    return lines, size, widest, beyond


def expected_lines(name, when):
    """The lines that docs/fill.md says the appearance shows.

    An empty name, for a certificate without a common name, shows
    "Digitally signed" alone, as a name that WinAnsiEncoding can't encode
    does.
    """
    signer = "Digitally signed"
    try:
        name.encode(WIN_ANSI)
    except UnicodeEncodeError:
        pass
    else:
        if name.strip():
            signer += f" by {name}"
    offset = when.utcoffset()
    sign = "-" if offset < timedelta() else "+"
    hours, minutes = divmod(int(abs(offset).total_seconds()) // 60, 60)
    return [signer, f"Date: {when:%Y-%m-%d %H:%M:%S} {sign}{hours:02d}:{minutes:02d}"]


def check_validators(path, stream, signature, name, fingerprint, openssl, signatures=1):
    """Check a signature of the PDF at this path with pdfsig and OpenSSL.

    pdfsig must find it valid, with its byte ranges and its /M, which it
    shows in the computer's time zone, among these many signatures, and
    OpenSSL must verify it with the signer of this fingerprint. Return
    pdfsig's entries and notes, as `run_pdfsig` gives them, and the ranges
    as pdfsig shows them.
    """
    start, before, resume, after = signature.byte_range
    status, entries, notes = run_pdfsig(path, name, signatures)
    assert status == 0, f"pdfsig exited with {status} on {path.stem}"
    assert entries["Signature Validation"] == "Signature is Valid.", entries
    ranges = f"[{start} - {start + before}], [{resume} - {resume + after}]"
    assert entries["Signed Ranges"] == ranges, entries["Signed Ranges"]
    shown = f"{signature.when.astimezone():%b %d %Y %H:%M:%S}"
    assert entries["Signing Time"] == shown, (
        f"pdfsig shows {entries['Signing Time']}, not {shown}"
    )
    status, found = run_openssl(openssl, stream, signature)
    assert status == 0, f"OpenSSL exited with {status} on {path.stem}"
    assert found == fingerprint, "OpenSSL found another signer"
    return entries, notes, ranges


def run_pdfsig(path, name, signatures=1):
    """Run pdfsig without certificate checks on a PDF with these many signatures.

    pdfsig lists every signature field, and says that the others aren't
    signed. Return its exit status, its entries for the field with this
    name, and the field's lines that aren't entries, such as `Total document
    signed`.
    """
    result = subprocess.run(
        ["pdfsig", "-nocert", str(path)], capture_output=True, text=True, check=False
    )
    blocks = re.split(r"^Signature #\d+:$", result.stdout, flags=re.MULTILINE)[1:]
    found, signed = None, 0
    for block in blocks:
        entries = dict(re.findall(r"^ {2}- ([^:\n]+): (.*)$", block, re.MULTILINE))
        notes = re.findall(r"^ {2}- ([^:\n]+)$", block, re.MULTILINE)
        if "The signature form field is not signed." not in block:
            signed += 1
        if entries.get("Signature Field Name") == name:
            found = entries, notes
    assert signed == signatures, f"pdfsig found {signed} signatures in {path.name}"
    assert found is not None, f"pdfsig didn't list {name} in {path.name}"
    return result.returncode, *found


def run_openssl(openssl, stream, signature):
    """Verify the CMS against the covered bytes with OpenSSL, without trust.

    Return its exit status and the SHA-256 fingerprint of the signer's
    certificate, or None when it fails.
    """
    start, before, resume, after = signature.byte_range
    with tempfile.TemporaryDirectory() as folder:
        content, signer = Path(folder, "covered"), Path(folder, "signer.pem")
        content.write_bytes(
            stream[start : start + before] + stream[resume : resume + after]
        )
        result = subprocess.run(
            [
                openssl,
                "cms",
                "-verify",
                "-binary",
                "-inform",
                "DER",
                "-noverify",
                "-content",
                content,
                "-signer",
                signer,
                "-out",
                os.devnull,
            ],
            input=signature.der,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            return result.returncode, None
        certificate = subprocess.run(
            [openssl, "x509", "-in", signer, "-outform", "DER"],
            capture_output=True,
            check=True,
        ).stdout
    return 0, sha256(certificate).hexdigest()


def check_signed(signed, directory, openssl):
    """Check a signed PDF with the tests' checks, pdfsig and OpenSSL, and save it.

    Return a description of what they found.
    """
    print("Checking", signed.label, flush=True)
    stream, name = signed.stream, signed.field
    path = directory / f"{signed.label}.pdf"
    path.write_bytes(stream)
    if signed.structure:
        assert_signature_widget(stream, signed.template, name)
    assert_signed_field(stream, name, signed.fingerprint)
    assert_ready_to_sign(stream)
    signature = read_signature(stream, name)
    assert signature.when is not None, f"{signed.label} has no signing time"

    entries, notes, ranges = check_validators(
        path, stream, signature, name, signed.fingerprint, openssl
    )
    _, _, resume, after = signature.byte_range
    assert resume + after == len(stream)
    assert "Total document signed" in notes, notes

    # pdfsig shows the CMS signing time, or /M when the CMS has none, as
    # Acrobat's own signatures do, in the computer's time zone
    allowed = (signature.when,) if signed.signing_time else (None, signature.when)
    assert signature.signed_at in allowed, (
        f"{signed.label} signs at {signature.signed_at}, but /M is {signature.when}"
    )
    signer = entries["Signer Certificate Common Name"]
    tests = "passed" if signed.structure else "passed but for the structure check"
    lines = [
        (
            f"{signed.label}: {name} on page {signed.page}, signed by {signer} "
            f"(SHA-256 {signed.fingerprint[:16]}...), "
            f"annotation flags {signature.flags}"
        ),
        f"    covers {ranges} of {len(stream)} bytes",
        (
            f"    tests' checks: {tests}; pdfsig: {entries['Signature Validation']} "
            "Total document signed; OpenSSL: verified, same signer"
        ),
        (
            f"    signing time: {signature.when} in /M and pdfsig; the CMS has none"
            if signature.signed_at is None
            else f"    signing time: {signature.when} in /M, the CMS and pdfsig"
        ),
    ]
    if signed.name is not None:
        shown, size, widest, beyond = describe_text(stream, name)
        expected = expected_lines(signed.name, signature.when)
        assert shown == expected, f"{signed.label} shows {shown}, not {expected}"
        fit = f"clipped by {beyond:.1f} pt" if beyond else "fits"
        lines += [
            f"    shows {shown!r}",
            f"    at {size:.2f} pt, widest line {widest:.1f} pt, {fit}",
        ]
    return lines


def check_copies(pdf, signed, directory, openssl):
    """Check that writing, clearing the caches and reopening keep the bytes.

    Each copy is checked again as check_signed checks the original.
    """
    path = directory / f"{signed.label}-written.pdf"
    pdf.write(str(path))
    copies = {"write()": path.read_bytes()}
    CacheControl.clear()
    copies["read() after CacheControl.clear()"] = pdf.read()
    for mode, options in MODES.items():
        copies[f"reopened ({mode})"] = PdfWrapper(str(path), **options).read()
    lines = []
    for label, copy in copies.items():
        assert copy == signed.stream, f"{label} changed the bytes of {signed.label}"
        check_signed(signed._replace(label=f"{signed.label}-copy"), directory, openssl)
        lines.append(f"    {label}: same bytes, checks passed again")
    (directory / f"{signed.label}-copy.pdf").unlink()
    return lines


def check_changed(signed, directory, openssl):
    """Change a covered byte, the PDF version in the header, and expect failures."""
    stream = signed.stream
    assert stream.startswith(b"%PDF-1."), "the PDF has another header"
    changed = stream[:7] + (b"4" if stream[7:8] == b"5" else b"5") + stream[8:]
    path = directory / f"{signed.label}-changed.pdf"
    path.write_bytes(changed)
    try:
        assert_signed_field(changed, signed.field, signed.fingerprint)
    except AssertionError as error:
        failed = str(error)
    else:
        msg = "the tests' checks passed a changed byte"
        raise AssertionError(msg)
    status, entries, _ = run_pdfsig(path, signed.field)
    # Poppler 26.12.0 exits with 1 for a digest mismatch, and 25.03.0, which
    # the development container has, with 0
    assert status in (0, 1), f"pdfsig exited with {status} on a changed byte"
    assert entries["Signature Validation"] == "Digest Mismatch.", entries
    signature = read_signature(changed, signed.field)
    openssl_status, _ = run_openssl(openssl, changed, signature)
    assert openssl_status != 0, "OpenSSL passed a changed byte"
    return [
        f"{signed.label} with {changed[:8].decode()} in its header:",
        f"    tests' checks: {failed}",
        f"    pdfsig exited with {status}: {entries['Signature Validation']}",
        f"    OpenSSL exited with {openssl_status}",
    ]


def find_cli():
    """The CLI of the PyPDFForm being checked, next to this Python.

    Another `pypdfform` on the path, such as one from Homebrew, would run
    another PyPDFForm.
    """
    command = Path(sys.executable).with_name("pypdfform")
    if not command.exists():
        msg = f"Install PyPDFForm with its CLI so {command} exists."
        raise SystemExit(msg)
    return command


def run_update(folder, path, properties):
    """Run `pypdfform update field` on the PDF, in place, with the properties."""
    styles = Path(folder, "styles.yaml")
    styles.write_text(yaml.safe_dump(properties, allow_unicode=True), encoding="utf-8")
    result = subprocess.run(
        [str(find_cli()), "update", "field", str(path), "-f", str(styles)],
        capture_output=True,
        text=True,
        env=WIDE,
        check=False,
    )
    styles.unlink()
    assert result.returncode == 0, f"the CLI failed: {result.stdout}{result.stderr}"


def run_cli(folder, source, data, passwords, *options):
    """Run `pypdfform fill` on the source with the data, as docs/fill.md does.

    The passwords go to standard input. Return the exit status, what it
    printed with its panels' borders and line breaks removed, and the output.
    """
    command = find_cli()
    data_path, output = Path(folder, "data.yaml"), Path(folder, "output.pdf")
    output.unlink(missing_ok=True)
    # in the order given, which fields are signed in
    data_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    result = subprocess.run(
        [
            str(command),
            *options,
            "fill",
            str(source),
            "-f",
            str(data_path),
            "-o",
            str(output),
            "--signature-passwords-from-stdin",
        ],
        input=json.dumps(passwords),
        capture_output=True,
        text=True,
        env=WIDE,
        check=False,
    )
    printed = " ".join(re.sub(r"[│╭╮╰╯─]", " ", result.stdout + result.stderr).split())
    return result.returncode, printed, output.read_bytes() if output.exists() else None


def expect_error(label, category, words, sign):
    """Expect sign() to raise this category of error, naming the words.

    The report names the category, which the User Guide documents.
    """
    try:
        sign()
    except category as error:
        message = str(error)
    else:
        msg = f"{label}: signing succeeded"
        raise AssertionError(msg)
    assert all(each in message for each in words), f"{label}: {message}"
    return [f"{label}: {category.__name__}: {message}"]


def expect_cli_error(label, result, words):
    """Expect the CLI to exit with status 2 and print the words."""
    status, printed, output = result
    assert status == 2, f"{label}: the CLI exited with {status}: {printed}"
    assert output is None, f"{label}: the CLI wrote a PDF"
    assert all(each in printed for each in words), f"{label}: {printed}"
    return [f"{label}: exit status 2: {printed}"]
