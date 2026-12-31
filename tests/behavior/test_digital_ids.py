import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from io import BytesIO

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.utils import CryptographyDeprecationWarning
from cryptography.x509.oid import ExtensionOID, NameOID

from PyPDFForm import InvalidInputError, InvalidOperationError
from PyPDFForm._lib.backends.signing import load_digital_id
from PyPDFForm._lib.model.digital_signature import DigitalSignature
from tests.support.builders import (
    get_certificate_fingerprint,
    make_builder_signature,
    make_certificate,
    make_digital_id,
    make_key,
    make_signing_chain,
    with_changed_byte,
    with_repeated_extensions,
    with_serial_number,
    with_version_1,
)
from tests.support.checks import (
    assert_detached_cms,
    assert_error_category,
    assert_hides_secrets,
    describe_cms,
    get_signing_time,
)

# loading a digital ID and signing with it, as the cryptography adapter does
# data with every byte value and every kind of line ending, which a signature
# must cover as it is
MIXED = b"%PDF-1.7\nfirst\r\nsecond\rthird\n\r" + bytes(range(256))
# the signing time of most tests, in a zone other than UTC
WHEN = datetime(2026, 12, 28, 14, 5, 9, tzinfo=timezone(timedelta(hours=-6)))
PASSWORD = "pässwörd-2389"
WRONG_PASSWORD = "wrong-pässwörd-2389"
CANNOT_PARSE = (
    "Cannot parse the digital ID for signature field '{key}' as PKCS#12. "
    "To draw an image, enable `draw_on_page`."
)
CANNOT_UNLOCK = (
    "Cannot unlock the digital ID for signature field '{key}'. "
    "Check the ID and password."
)
SIZES = "PyPDFForm signs with RSA keys of 2048 to 4096 bits."
DESCRIBED = "digital ID for signature field 'signature'"
# the validity of a certificate that expired, and of one that isn't valid yet
EXPIRED = (datetime(2020, 1, 1, tzinfo=UTC), datetime(2021, 1, 1, tzinfo=UTC))
FUTURE = (datetime(2090, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC))


def _own(kind="rsa", size=2048, name="Jane Roe", **options):
    # a key of this kind and size and its own certificate for this name, made
    # with these options of make_certificate
    key = make_key(kind, size)
    return key, make_certificate(key, name, **options)


def _sign(data):
    # the signature of MIXED that the digital ID in the PKCS#12 data, without
    # a password, makes
    with load_digital_id(data, None, DESCRIBED) as identity:
        return identity.sign(MIXED, WHEN)


def _assert_certificates(der, *certificates):
    # the CMS object holds these certificates and no others, in any order
    assert sorted(describe_cms(der)["certificates"]) == sorted(
        get_certificate_fingerprint(each) for each in certificates
    )


@pytest.mark.parametrize(
    ("password", "given"),
    [
        (PASSWORD.encode(), PASSWORD),
        (PASSWORD.encode(), PASSWORD.encode()),
        (None, None),
        (None, ""),
    ],
    ids=["text", "bytes", "none", "empty-text"],
)
@pytest.mark.parametrize("source", ["bytes", "path", "pathlike", "reader"])
def test_sign_with_digital_signature(tmp_path, password, given, source):
    key, certificate = _own()
    data = make_digital_id(key, certificate, password=password)
    path = tmp_path / "signer.p12"
    path.write_bytes(data)
    sources = {
        "bytes": data,
        "path": str(path),
        "pathlike": path,
        "reader": BytesIO(data),
    }

    with DigitalSignature(sources[source], password=given).load(
        "signature"
    ) as identity:
        name = identity.name
        der = identity.sign(MIXED, WHEN)

    assert name == "Jane Roe"
    assert_detached_cms(MIXED, der, get_certificate_fingerprint(certificate))


def test_signature_profile():
    key, certificate = _own()

    der = _sign(make_digital_id(key, certificate))

    # SHA-256 and RSA PKCS #1 v1.5, without the data; the signing time is the
    # computer's clock, and no timestamp token, which would be an unsigned
    # attribute, is asked for
    assert describe_cms(der) == {
        "certificates": [get_certificate_fingerprint(certificate)],
        "detached": True,
        "digest": "sha256",
        "digest_algorithms": ["sha256"],
        "signature": "rsassa_pkcs1v15",
        "signed_attributes": [
            "content_type",
            "signing_time",
            "message_digest",
            "smime_capabilities",
        ],
        "unsigned_attributes": [],
    }


def _builder_case(kind):
    # a key, its certificate and the intermediate certificates of a kind of
    # digital ID
    if kind == "chain":
        chain = make_signing_chain()
        return *chain["signer"], [chain["intermediate"][1]]
    key, certificate = _own(size=4096 if kind == "4096" else 2048)
    changes = {
        "2048": lambda: certificate,
        "4096": lambda: certificate,
        "negative-serial": lambda: with_serial_number(certificate, key, -128),
        "high-bit-serial": lambda: with_serial_number(certificate, key, 2**159),
        "version-1": lambda: with_version_1(certificate, key),
    }
    return key, changes[kind](), []


@pytest.mark.filterwarnings("ignore:Parsed a serial number")
@pytest.mark.parametrize(
    "kind",
    ["2048", "4096", "chain", "negative-serial", "high-bit-serial", "version-1"],
)
def test_signature_matches_cryptography_builder(kind):
    # the signature is the bytes that cryptography's PKCS7SignatureBuilder
    # makes, which PyPDFForm signed with before, at the builder's own
    # signing time: the same structure, certificates in the same order, the
    # signer's issuer and serial number as the certificate encodes them, and
    # the same signed attributes
    key, certificate, others = _builder_case(kind)
    expected = make_builder_signature(MIXED, key, certificate, others)
    signing_time = get_signing_time(expected)
    assert signing_time is not None
    when = signing_time[1]

    with load_digital_id(
        make_digital_id(key, certificate, others), None, DESCRIBED
    ) as identity:
        der = identity.sign(MIXED, when)

    assert der == expected


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (WHEN, ("utc_time", datetime(2026, 12, 28, 20, 5, 9, tzinfo=UTC))),
        (
            datetime(2026, 12, 28, 20, 5, 9, 999999, tzinfo=UTC),
            ("utc_time", datetime(2026, 12, 28, 20, 5, 9, tzinfo=UTC)),
        ),
        (
            datetime(1950, 1, 1, tzinfo=UTC),
            ("utc_time", datetime(1950, 1, 1, tzinfo=UTC)),
        ),
        (
            datetime(2049, 12, 31, 23, 59, 59, tzinfo=UTC),
            ("utc_time", datetime(2049, 12, 31, 23, 59, 59, tzinfo=UTC)),
        ),
        (
            datetime(1949, 12, 31, 23, 59, 59, tzinfo=UTC),
            ("generalized_time", datetime(1949, 12, 31, 23, 59, 59, tzinfo=UTC)),
        ),
        (
            datetime(2050, 1, 1, tzinfo=UTC),
            ("generalized_time", datetime(2050, 1, 1, tzinfo=UTC)),
        ),
    ],
    ids=["zone", "microseconds", "1950", "2049", "1949", "2050"],
)
def test_signing_time(when, expected):
    # the signing time is the one given, in UTC and to the second; RFC 5652
    # encodes the years 1950 through 2049 as UTCTime and others as
    # GeneralizedTime
    key, certificate = _own()

    with load_digital_id(
        make_digital_id(key, certificate), None, DESCRIBED
    ) as identity:
        der = identity.sign(MIXED, when)

    assert get_signing_time(der) == expected
    assert_detached_cms(MIXED, der, get_certificate_fingerprint(certificate))


@pytest.mark.parametrize(
    "changed",
    [
        MIXED.replace(b"\r\n", b"\n"),
        MIXED.replace(b"\n", b"\r\n"),
        MIXED[:-1],
        MIXED + b"\n",
    ],
    ids=["lf", "crlf", "shorter", "longer"],
)
def test_signature_covers_bytes_as_given(changed):
    key, certificate = _own()
    der = _sign(make_digital_id(key, certificate))

    with pytest.raises(AssertionError, match="doesn't match the covered bytes"):
        assert_detached_cms(changed, der, get_certificate_fingerprint(certificate))


@pytest.mark.parametrize("size", [2048, 4096])
@pytest.mark.parametrize("usage", ["signing", "nonrepudiation", "none"])
def test_sign_with_key(size, usage):
    key, certificate = _own(size=size, usage=usage)

    der = _sign(make_digital_id(key, certificate))

    assert_detached_cms(MIXED, der, get_certificate_fingerprint(certificate))


@pytest.mark.parametrize(
    "others",
    [
        ["intermediate", "root", "unrelated"],
        ["root", "unrelated", "intermediate"],
        ["intermediate"],
        ["signer", "intermediate"],
    ],
    ids=["chain-first", "chain-last", "without-root", "signer-again"],
)
def test_signature_has_issuing_chain(others):
    chain = make_signing_chain()
    unrelated_key = make_key(label="unrelated")
    certificates = {name: certificate for name, (_, certificate) in chain.items()}
    certificates["unrelated"] = make_certificate(unrelated_key, "Unrelated CA", ca=True)
    key, signer = chain["signer"]

    der = _sign(make_digital_id(key, signer, [certificates[n] for n in others]))

    _assert_certificates(der, signer, certificates["intermediate"])
    assert_detached_cms(MIXED, der, get_certificate_fingerprint(signer))


def test_signature_leaves_out_impostor_issuer():
    # a certificate with the intermediate's name but another key didn't issue
    # the signer's certificate
    chain = make_signing_chain()
    root_key, root = chain["root"]
    key, signer = chain["signer"]
    impostor = make_certificate(
        make_key(label="impostor"), "Intermediate CA", (root_key, "Root CA"), ca=True
    )

    der = _sign(make_digital_id(key, signer, [impostor, root]))

    _assert_certificates(der, signer)


@pytest.mark.parametrize(
    ("others", "expected"),
    [
        (["rollover", "old-root"], ["rollover"]),
        (["old-root", "rollover"], ["rollover"]),
        (["new-root", "rollover", "old-root"], ["rollover"]),
        (["rollover"], ["rollover"]),
        (["new-root", "old-root"], []),
    ],
    ids=["rollover-first", "rollover-last", "new-root-first", "rollover-only", "roots"],
)
def test_signature_keeps_rollover_certificate(others, expected):
    # the CA's old key certified its new key under the same name, and the new
    # key issued the signer's certificate; that rollover certificate names
    # itself as its issuer but isn't self-signed, and a recipient that trusts
    # only the old root needs it
    old_key, new_key, key = make_key(label="old"), make_key(label="new"), make_key()
    certificates = {
        "old-root": make_certificate(old_key, "CA", ca=True),
        "new-root": make_certificate(new_key, "CA", ca=True),
        "rollover": make_certificate(new_key, "CA", (old_key, "CA"), ca=True),
    }
    signer = make_certificate(key, "Jane Roe", (new_key, "CA"))

    der = _sign(make_digital_id(key, signer, [certificates[n] for n in others]))

    _assert_certificates(der, signer, *(certificates[n] for n in expected))
    assert_detached_cms(MIXED, der, get_certificate_fingerprint(signer))


@pytest.mark.parametrize("cycle", ["authorities", "signer"])
def test_signature_chain_stops_at_cycle(cycle):
    # A issued the signer's certificate, and B issued A's while A issued B's,
    # or the signer's key issued A's, and the ID has the signer's certificate
    # again; each certificate is in the signature once
    key, key_a, key_b = make_key(), make_key(label="a"), make_key(label="b")
    issuer_of_a = (key_b, "B") if cycle == "authorities" else (key, "Jane Roe")
    authority_a = make_certificate(key_a, "A", issuer_of_a, ca=True)
    authority_b = make_certificate(key_b, "B", (key_a, "A"), ca=True)
    signer = make_certificate(key, "Jane Roe", (key_a, "A"))
    others = {
        "authorities": [authority_a, authority_b],
        "signer": [authority_a, signer],
    }
    expected = {"authorities": [authority_a, authority_b], "signer": [authority_a]}

    der = _sign(make_digital_id(key, signer, others[cycle]))

    _assert_certificates(der, signer, *expected[cycle])


def test_sign_with_nonpositive_serial_number():
    # cryptography warns, when it loads the certificate, that a later version
    # won't, and the warning reaches the caller; the ID still signs
    key, certificate = _own()
    certificate = with_serial_number(certificate, key, -12345)

    with pytest.warns(CryptographyDeprecationWarning, match="serial number"):
        der = _sign(make_digital_id(key, certificate))

    assert_detached_cms(MIXED, der, get_certificate_fingerprint(certificate))


@pytest.mark.parametrize(
    ("damage", "password", "message"),
    [
        (lambda data: data[: len(data) // 2], PASSWORD, CANNOT_PARSE),
        (lambda data: b"", None, CANNOT_PARSE),
        (lambda data: data, None, CANNOT_UNLOCK),
        (lambda data: data, WRONG_PASSWORD, CANNOT_UNLOCK),
        (lambda data: data, "", CANNOT_UNLOCK),
        (
            lambda data: with_changed_byte(data, 200, bytes([data[200] ^ 1])),
            PASSWORD,
            CANNOT_UNLOCK,
        ),
    ],
    ids=["truncated", "empty", "missing", "incorrect", "empty-password", "damaged"],
)
def test_reject_digital_id_load(damage, password, message):
    data = damage(make_digital_id(*_own(), password=PASSWORD.encode()))

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(data, password=password).load("signature")

    assert str(error.value) == message.format(key="signature")
    assert_error_category(error.value, InvalidInputError, ValueError)
    # cryptography's error is the cause, but its wording isn't in the message
    assert type(error.value.__cause__) is ValueError
    assert "PKCS12" not in str(error.value)
    assert_hides_secrets(error.value, PASSWORD, WRONG_PASSWORD)


@pytest.mark.parametrize(
    ("password", "problem"),
    [
        ("nul\x00pässwörd", "can't contain a NUL character"),
        (b"nul\x00secret", "can't contain a NUL character"),
        (b"bad\xffsecret", "isn't valid UTF-8"),
    ],
    ids=["text-nul", "bytes-nul", "bytes-not-utf-8"],
)
def test_reject_password_before_loading(capfd, password, problem):
    # cryptography panics on a NUL character and prints the password's bytes
    # before Python can handle the error, and raises a TypeError for bytes that
    # aren't UTF-8, so neither password reaches it
    data = make_digital_id(*_own(), password=PASSWORD.encode())

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(data, password=password).load("signature")

    assert str(error.value) == f"The password for the {DESCRIBED} {problem}."
    assert_error_category(error.value, InvalidInputError, ValueError)
    # the decoding error, which holds the password, isn't kept
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert_hides_secrets(error.value, password)
    assert capfd.readouterr() == ("", "")


def test_reject_password_for_unprotected_id():
    data = make_digital_id(*_own())

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(data, password=WRONG_PASSWORD).load("signature")

    assert str(error.value) == CANNOT_UNLOCK.format(key="signature")
    assert_hides_secrets(error.value, WRONG_PASSWORD)


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        (
            lambda: (None, None, [make_certificate(make_key(), "Jane Roe")]),
            f"The {DESCRIBED} has no private key.",
        ),
        (
            lambda: (
                make_key(),
                None,
                [make_certificate(make_key(label="other"), "John Doe")],
            ),
            f"The {DESCRIBED} has no certificate for its private key.",
        ),
        (
            lambda: (*_own("ec"), []),
            f"The {DESCRIBED} doesn't have an RSA key. {SIZES}",
        ),
        (
            lambda: (*_own("ed25519"), []),
            f"The {DESCRIBED} doesn't have an RSA key. {SIZES}",
        ),
        (
            lambda: (*_own(size=1024), []),
            f"The {DESCRIBED} has a 1024-bit RSA key. {SIZES}",
        ),
        (
            lambda: (*_own(size=4104), []),
            f"The {DESCRIBED} has a 4104-bit RSA key. {SIZES}",
        ),
        (
            lambda: (*_own(usage="encryption"), []),
            f"The certificate of the {DESCRIBED} doesn't allow digital signatures.",
        ),
        (
            lambda: (*_own(valid=EXPIRED), []),
            f"The certificate of the {DESCRIBED} expired on 2021-01-01 00:00:00 UTC.",
        ),
        (
            lambda: (*_own(valid=FUTURE), []),
            (
                f"The certificate of the {DESCRIBED} isn't valid until "
                "2090-01-01 00:00:00 UTC."
            ),
        ),
    ],
    ids=[
        "no-key",
        "no-certificate",
        "ec",
        "ed25519",
        "rsa-1024",
        "rsa-4104",
        "encryption-only",
        "expired",
        "not-yet-valid",
    ],
)
def test_reject_unusable_digital_id(contents, message):
    data = make_digital_id(*contents(), password=PASSWORD.encode())

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(data, password=PASSWORD).load("signature")

    assert str(error.value) == message
    assert_error_category(error.value, InvalidInputError, ValueError)
    assert_hides_secrets(error.value, PASSWORD)


def _with_extension(oid, value):
    # a certificate maker for "key" whose extension of this OID has these
    # bytes, encoded as hexadecimal, as its value
    extension = x509.UnrecognizedExtension(oid, bytes.fromhex(value))
    return lambda key: make_certificate(
        key, "Jane Roe", usage="none", extensions=[extension]
    )


@pytest.mark.parametrize(
    ("certificate", "causes"),
    [
        (_with_extension(ExtensionOID.KEY_USAGE, "0500"), (ValueError,)),
        (
            lambda key: with_repeated_extensions(
                make_certificate(key, "Jane Roe"), key
            ),
            (x509.DuplicateExtension,),
        ),
        # a subject alternative name that is an EDIPartyName, and one that is
        # an x400Address
        (
            _with_extension(
                ExtensionOID.SUBJECT_ALTERNATIVE_NAME, "3007a505a1030c0141"
            ),
            (x509.UnsupportedGeneralNameType,),
        ),
        (
            _with_extension(ExtensionOID.SUBJECT_ALTERNATIVE_NAME, "3004a3023000"),
            (x509.UnsupportedGeneralNameType,),
        ),
        (_with_extension(ExtensionOID.TLS_FEATURE, "3000"), (TypeError,)),
        # cryptography 50 raises a KeyError for the unknown feature 1, and 51 a
        # ValueError
        (
            _with_extension(ExtensionOID.TLS_FEATURE, "3003020101"),
            (KeyError, ValueError),
        ),
    ],
    ids=[
        "key-usage-null",
        "repeated",
        "edi-party-name",
        "x400-address",
        "tls-feature-empty",
        "tls-feature-unknown",
    ],
)
def test_reject_unreadable_extensions(certificate, causes):
    # the bundle loads, and cryptography reads the extensions only when the
    # key usage is checked
    key = make_key()
    data = make_digital_id(key, certificate(key), password=PASSWORD.encode())

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(data, password=PASSWORD).load("signature")

    assert str(error.value) == (
        f"The certificate of the {DESCRIBED} has extensions that can't be read."
    )
    assert_error_category(error.value, InvalidInputError, ValueError)
    assert type(error.value.__cause__) in causes
    assert_hides_secrets(error.value, PASSWORD)


def test_reject_certificate_of_other_key(monkeypatch):
    # cryptography won't put a key and another key's certificate in one
    # bundle, but signing with another key would make a signature that
    # doesn't verify
    key = make_key()
    certificate = make_certificate(make_key(label="other"), "Jane Roe")
    monkeypatch.setattr(
        pkcs12,
        "load_key_and_certificates",
        lambda data, password: (key, certificate, []),
    )

    with pytest.raises(InvalidInputError) as error:
        load_digital_id(b"", None, DESCRIBED)

    assert str(error.value) == (
        f"The certificate of the {DESCRIBED} doesn't match its private key."
    )
    assert_error_category(error.value, InvalidInputError, ValueError)


def test_unknown_load_error_passes_through(monkeypatch):
    # only cryptography's known errors are PyPDFForm's
    def load(data, password):
        msg = "unexpected"
        raise ValueError(msg)

    monkeypatch.setattr(pkcs12, "load_key_and_certificates", load)

    with pytest.raises(ValueError, match="^unexpected$") as error:
        load_digital_id(b"", None, DESCRIBED)

    assert not isinstance(error.value, InvalidInputError)


def test_digital_id_forgets_key():
    data = make_digital_id(*_own())

    with load_digital_id(data, None, DESCRIBED) as identity:
        pass

    assert identity.name == "Jane Roe"
    with pytest.raises(InvalidOperationError) as error:
        identity.sign(MIXED, WHEN)
    assert str(error.value) == (
        "The digital ID can't sign after its `with` statement ends."
    )
    assert_error_category(error.value, InvalidOperationError, ValueError)


def test_digital_id_forgets_key_after_error():
    data = make_digital_id(*_own())

    identity = load_digital_id(data, None, DESCRIBED)
    with pytest.raises(KeyError), identity:
        raise KeyError

    with pytest.raises(InvalidOperationError):
        identity.sign(MIXED, WHEN)


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ([(NameOID.COMMON_NAME, "Jane Roe")], "Jane Roe"),
        (
            [(NameOID.COMMON_NAME, "Signers"), (NameOID.COMMON_NAME, "Jane Roe")],
            "Jane Roe",
        ),
        ([(NameOID.ORGANIZATION_NAME, "Example")], None),
    ],
    ids=["named", "most-specific", "without-name"],
)
def test_digital_id_name(subject, expected):
    name = x509.Name([x509.NameAttribute(oid, value) for oid, value in subject])
    data = make_digital_id(*_own(name=name))

    with load_digital_id(data, None, DESCRIBED) as identity:
        assert identity.name == expected


def test_import_leaves_signing_modules_unloaded(pytestconfig):
    # cryptography's modules for keys, certificates and PKCS load when a
    # digital ID is first loaded, so a program that never signs doesn't pay
    # for them; a new process, since tests in this one may have loaded them.
    # This process already covers the import, so coverage doesn't trace it
    env = {**os.environ}
    env.pop("COVERAGE_PROCESS_CONFIG", None)
    env.pop("COVERAGE_PROCESS_START", None)
    modules = [
        "cryptography.x509",
        "cryptography.hazmat.primitives.asymmetric.rsa",
        "cryptography.hazmat.primitives.serialization.pkcs12",
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys, PyPDFForm; print([m for m in {modules!r} if m in sys.modules])",
        ],
        cwd=pytestconfig.rootpath,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )

    assert result.stdout == "[]\n"
