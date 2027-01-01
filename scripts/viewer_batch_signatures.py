"""Sign both fields of page 5 of the full-key sample in one fill, and check them.

scripts/viewer_signatures.py runs this for `make viewers`, as #2395 asks.
Python signs Signature17, then Signature19, and the CLI signs them in the
opposite order, as the YAML of docs/fill.md gives them. A third PDF splits
Signature19 into a field with a kid widget, which pyHanko doesn't accept in
a later revision. Each signature is checked with the tests' checks, pdfsig,
OpenSSL and pyHanko, and a changed byte in the header must fail every
signature, and one in the last revision only the last. See docs/dev_test.md.
"""

from typing import NamedTuple

from PyPDFForm import PdfWrapper
from scripts.signature_checks import (
    Signer,
    check_pdfsig_time,
    describe_text,
    expected_lines,
    read_signature,
    run_cli,
    run_openssl,
    run_pdfsig,
)
from tests.support.builders import with_split_widgets
from tests.support.checks import (
    assert_ready_to_sign,
    assert_signed_field,
    assert_signed_revisions,
    get_modification,
    get_revisions,
)


class Batch(NamedTuple):
    """A PDF that one fill signed, and the field and signer of each revision."""

    label: str
    stream: bytes
    signers: tuple[tuple[str, Signer], ...]


def batch_signatures(template, signers, folder):
    """Sign Signature17 and Signature19 of the template in one fill.

    `signers` gives the signer of Signature17, then of Signature19.
    Return the signed PDFs by label.
    """
    john, jane = signers
    in_page_order = (("Signature17", john), ("Signature19", jane))
    # the Python example of docs/fill.md
    python = (
        PdfWrapper(str(template))
        .fill({key: signer.identity() for key, signer in in_page_order})
        .read()
    )
    # the CLI example, in the opposite order
    reversed_order = in_page_order[::-1]
    status, printed, cli = run_cli(
        folder,
        template,
        {key: str(signer.path) for key, signer in reversed_order},
        {key: signer.password for key, signer in reversed_order},
    )
    assert status == 0, f"the CLI failed: {printed}"
    # the later field's widget is a kid of the field
    split = with_split_widgets(template.read_bytes(), "Signature19", 1)
    separate = (
        PdfWrapper(split)
        .fill({key: signer.identity() for key, signer in in_page_order})
        .read()
    )
    return {
        "batch-python": Batch("batch-python", python, in_page_order),
        "batch-cli": Batch("batch-cli", cli, reversed_order),
        "batch-separate-widget": Batch(
            "batch-separate-widget", separate, in_page_order
        ),
    }


def check_batch(batch, directory, openssl):
    """Check each signature of a batch, and save it.

    Return a description of what the checks found.
    """
    print("Checking", batch.label, flush=True)
    stream = batch.stream
    path = directory / f"{batch.label}.pdf"
    path.write_bytes(stream)
    assert_signed_revisions(
        stream, [(key, signer.fingerprint) for key, signer in batch.signers]
    )
    revisions = get_revisions(stream)
    assert_ready_to_sign(stream[: revisions[0].end])
    lines = [f"{batch.label}: {len(revisions)} revisions, {len(stream)} bytes"]
    for number, (revision, (key, signer)) in enumerate(
        zip(revisions, batch.signers, strict=True), 1
    ):
        last = number == len(revisions)
        signature = read_signature(stream, key)
        start, before, resume, after = signature.byte_range
        assert resume + after == revision.end, f"{key} doesn't end its revision"
        status, entries, notes = run_pdfsig(path, key, len(revisions))
        assert status == 0, f"pdfsig exited with {status} on {batch.label}"
        assert entries["Signature Validation"] == "Signature is Valid.", entries
        ranges = f"[{start} - {start + before}], [{resume} - {resume + after}]"
        assert entries["Signed Ranges"] == ranges, entries["Signed Ranges"]
        coverage = "Total document signed" if last else "Not total document signed"
        assert coverage in notes, notes
        status, fingerprint = run_openssl(openssl, stream, signature)
        assert status == 0, f"OpenSSL exited with {status} on {batch.label}"
        assert fingerprint == signer.fingerprint, "OpenSSL found another signer"
        assert signature.signed_at == signature.when, f"{key}'s CMS signing time"
        check_pdfsig_time(entries, signature.when)
        modification = get_modification(stream, key)
        assert modification.intact, f"pyHanko: {key} doesn't match its bytes"
        assert modification.valid, f"pyHanko: {key} isn't valid"
        shown, _, _, _ = describe_text(stream, key)
        expected = expected_lines(signer.name, signature.when)
        assert shown == expected, f"{key} shows {shown}, not {expected}"
        docmdp = {True: "allowed", False: "not allowed", None: "not given"}
        lines += [
            (
                f"    revision {number}: {key}, signed by "
                f"{entries['Signer Certificate Common Name']} "
                f"(SHA-256 {signer.fingerprint[:16]}...), annotation flags "
                f"{signature.flags}"
            ),
            f"        covers {ranges}, to the end of revision {number}",
            (
                f"        tests' checks: passed; pdfsig: "
                f"{entries['Signature Validation']} {coverage}; OpenSSL: "
                "verified, same signer"
            ),
            (
                f"        pyHanko: intact and valid; later revisions: "
                f"{modification.level}, DocMDP {docmdp[modification.docmdp_ok]}"
            ),
            f"        signing time: {signature.when} in /M, the CMS and pdfsig",
            f"        shows {shown!r}",
        ]
    return lines


def check_batch_changes(batch, directory, openssl):
    """Change a byte that every signature covers, then one only the last covers.

    The first, in the header, must fail every signature. The second, the
    last hexadecimal digit of the second file identifier in the last
    revision's trailer, must fail only the last.
    """
    stream, revisions = batch.stream, get_revisions(batch.stream)
    changed_header = stream[:7] + (b"4" if stream[7:8] == b"5" else b"5") + stream[8:]
    trailer = stream.rindex(b"trailer")
    digit = stream.index(b"> ]", trailer) - 1
    changed_last = bytearray(stream)
    changed_last[digit] = ord("1") if stream[digit] != ord("1") else ord("2")
    lines = []
    for suffix, changed, failing in [
        ("changed", changed_header, len(revisions)),
        ("changed-last", bytes(changed_last), 1),
    ]:
        path = directory / f"{batch.label}-{suffix}.pdf"
        path.write_bytes(changed)
        lines.append(f"{path.name}, {failing} of {len(revisions)} should fail:")
        for number, (revision, (key, signer)) in enumerate(
            zip(revisions, batch.signers, strict=True), 1
        ):
            fails = number > len(revisions) - failing
            try:
                assert_signed_field(changed, key, signer.fingerprint, revision.end)
            except AssertionError:
                tests = "failed"
            else:
                tests = "passed"
            status, entries, _ = run_pdfsig(path, key, len(revisions))
            assert status in (0, 1), f"pdfsig exited with {status} on {path.name}"
            validation = entries["Signature Validation"]
            openssl_status, _ = run_openssl(
                openssl, changed, read_signature(changed, key)
            )
            assert (tests == "failed") == fails, f"{path.name}: {key} {tests}"
            expected = "Digest Mismatch." if fails else "Signature is Valid."
            assert validation == expected, f"{path.name}: {key}: {validation}"
            assert (openssl_status != 0) == fails, f"{path.name}: {key}: OpenSSL"
            lines.append(
                f"    {key}: tests' checks {tests}; pdfsig: {validation}; "
                f"OpenSSL exited with {openssl_status}"
            )
    return lines
