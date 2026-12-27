import copy
import os
import pickle
from datetime import UTC, datetime
from io import BytesIO, StringIO

import pytest
from cryptography import x509
from cryptography.utils import CryptographyDeprecationWarning
from cryptography.x509.oid import ExtensionOID, NameOID

from PyPDFForm import InvalidInputError, InvalidOperationError
from PyPDFForm._lib.backends import signing
from PyPDFForm._lib.backends.signing import load_digital_id
from PyPDFForm._lib.model.digital_signature import DigitalSignature
from tests.support.builders import (
    get_certificate_fingerprint,
    make_certificate,
    make_digital_id,
    make_key,
    make_signing_chain,
    with_repeated_extensions,
    with_serial_number,
)
from tests.support.checks import (
    assert_detached_cms,
    assert_error_category,
    assert_hides_secrets,
    describe_cms,
)

# data with every byte value and every kind of line ending, which a signature
# must cover as it is
MIXED = b"%PDF-1.7\nfirst\r\nsecond\rthird\n\r" + bytes(range(256))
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


def _sign(data, password=None, key="signature"):
    # the name of the signer and the signature of MIXED that the digital ID in
    # the PKCS#12 data makes, with the password, bytes or None
    with load_digital_id(data, password, key) as identity:
        return identity.name, identity.sign(MIXED)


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
    key = make_key()
    certificate = make_certificate(key, "Jane Roe")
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
        der = identity.sign(MIXED)

    assert name == "Jane Roe"
    assert_detached_cms(MIXED, der, get_certificate_fingerprint(certificate))


def test_signature_profile():
    key = make_key()
    certificate = make_certificate(key, "Jane Roe")

    _, der = _sign(make_digital_id(key, certificate))

    # SHA-256 and RSA PKCS #1 v1.5, without the data; the signing time is the
    # computer's clock, and no timestamp token, which would be an unsigned
    # attribute, is asked for
    assert describe_cms(der) == {
        "certificates": [get_certificate_fingerprint(certificate)],
        "detached": True,
        "digest": "sha256",
        "signature": "rsassa_pkcs1v15",
        "signed_attributes": [
            "content_type",
            "signing_time",
            "message_digest",
            "smime_capabilities",
        ],
        "unsigned_attributes": [],
    }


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
    key = make_key()
    certificate = make_certificate(key, "Jane Roe")
    _, der = _sign(make_digital_id(key, certificate))

    with pytest.raises(AssertionError, match="doesn't match the covered bytes"):
        assert_detached_cms(changed, der, get_certificate_fingerprint(certificate))


@pytest.mark.parametrize("size", [2048, 4096])
@pytest.mark.parametrize("usage", ["signing", "nonrepudiation", "none"])
def test_sign_with_key(size, usage):
    key = make_key(size=size)
    certificate = make_certificate(key, "Jane Roe", usage=usage)

    _, der = _sign(make_digital_id(key, certificate))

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

    _, der = _sign(make_digital_id(key, signer, [certificates[n] for n in others]))

    assert sorted(describe_cms(der)["certificates"]) == sorted(
        get_certificate_fingerprint(each)
        for each in (signer, certificates["intermediate"])
    )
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

    _, der = _sign(make_digital_id(key, signer, [impostor, root]))

    assert describe_cms(der)["certificates"] == [get_certificate_fingerprint(signer)]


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

    _, der = _sign(make_digital_id(key, signer, [certificates[n] for n in others]))

    assert sorted(describe_cms(der)["certificates"]) == sorted(
        get_certificate_fingerprint(each)
        for each in [signer, *(certificates[n] for n in expected)]
    )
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

    _, der = _sign(make_digital_id(key, signer, others[cycle]))

    assert sorted(describe_cms(der)["certificates"]) == sorted(
        get_certificate_fingerprint(each) for each in [signer, *expected[cycle]]
    )


def test_sign_with_nonpositive_serial_number():
    # cryptography warns, when it loads the certificate, that a later version
    # won't, and the warning reaches the caller; the ID still signs
    key = make_key()
    certificate = with_serial_number(make_certificate(key, "Jane Roe"), key, -12345)

    with pytest.warns(CryptographyDeprecationWarning, match="serial number"):
        _, der = _sign(make_digital_id(key, certificate))

    assert_detached_cms(MIXED, der, get_certificate_fingerprint(certificate))


@pytest.mark.parametrize(
    "image", ["sample_signature.png", "sample_png_image.png", "sample_image.jpg"]
)
@pytest.mark.parametrize("key", ["signature", "applicant.signature"])
def test_reject_image_as_digital_id(image_samples, image, key):
    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(os.path.join(image_samples, image)).load(key)

    assert str(error.value) == CANNOT_PARSE.format(key=key)
    assert_error_category(error.value, InvalidInputError, ValueError)
    assert type(error.value.__cause__) is ValueError


@pytest.mark.parametrize(
    ("damage", "password", "message"),
    [
        (lambda data: data[: len(data) // 2], PASSWORD, CANNOT_PARSE),
        (lambda data: b"", None, CANNOT_PARSE),
        (lambda data: data, None, CANNOT_UNLOCK),
        (lambda data: data, WRONG_PASSWORD, CANNOT_UNLOCK),
        (lambda data: data, "", CANNOT_UNLOCK),
        (
            lambda data: data[:200] + bytes([data[200] ^ 1]) + data[201:],
            PASSWORD,
            CANNOT_UNLOCK,
        ),
    ],
    ids=["truncated", "empty", "missing", "incorrect", "empty-password", "damaged"],
)
def test_reject_digital_id_load(damage, password, message):
    key = make_key()
    data = damage(
        make_digital_id(
            key, make_certificate(key, "Jane Roe"), password=PASSWORD.encode()
        )
    )

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(data, password=password).load("signature")

    assert str(error.value) == message.format(key="signature")
    assert_error_category(error.value, InvalidInputError, ValueError)
    # cryptography's error is the cause, but its wording isn't in the message
    assert type(error.value.__cause__) is ValueError
    assert "PKCS12" not in str(error.value)
    assert_hides_secrets(error.value, PASSWORD, PASSWORD.encode(), WRONG_PASSWORD)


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
    key = make_key()
    data = make_digital_id(
        key, make_certificate(key, "Jane Roe"), password=PASSWORD.encode()
    )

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
    key = make_key()
    data = make_digital_id(key, make_certificate(key, "Jane Roe"))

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
            lambda: (make_key("ec"), make_certificate(make_key("ec"), "Jane Roe"), []),
            f"The {DESCRIBED} doesn't have an RSA key. {SIZES}",
        ),
        (
            lambda: (
                make_key("ed25519"),
                make_certificate(make_key("ed25519"), "Jane Roe"),
                [],
            ),
            f"The {DESCRIBED} doesn't have an RSA key. {SIZES}",
        ),
        (
            lambda: (
                make_key(size=1024),
                make_certificate(make_key(size=1024), "Jane Roe"),
                [],
            ),
            f"The {DESCRIBED} has a 1024-bit RSA key. {SIZES}",
        ),
        (
            lambda: (
                make_key(size=4104),
                make_certificate(make_key(size=4104), "Jane Roe"),
                [],
            ),
            f"The {DESCRIBED} has a 4104-bit RSA key. {SIZES}",
        ),
        (
            lambda: (
                make_key(),
                make_certificate(make_key(), "Jane Roe", usage="encryption"),
                [],
            ),
            f"The certificate of the {DESCRIBED} doesn't allow digital signatures.",
        ),
        (
            lambda: (
                make_key(),
                make_certificate(make_key(), "Jane Roe", valid=EXPIRED),
                [],
            ),
            f"The certificate of the {DESCRIBED} expired on 2021-01-01 00:00:00 UTC.",
        ),
        (
            lambda: (
                make_key(),
                make_certificate(make_key(), "Jane Roe", valid=FUTURE),
                [],
            ),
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
    assert_hides_secrets(error.value, PASSWORD, PASSWORD.encode())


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
    assert_hides_secrets(error.value, PASSWORD, PASSWORD.encode())


def test_reject_certificate_of_other_key(monkeypatch):
    # cryptography won't put a key and another key's certificate in one
    # bundle, but signing with another key would make a signature that
    # doesn't verify
    key = make_key()
    certificate = make_certificate(make_key(label="other"), "Jane Roe")
    monkeypatch.setattr(
        signing.pkcs12,
        "load_key_and_certificates",
        lambda data, password: (key, certificate, []),
    )

    with pytest.raises(InvalidInputError) as error:
        load_digital_id(b"", None, "signature")

    assert str(error.value) == (
        f"The certificate of the {DESCRIBED} doesn't match its private key."
    )
    assert_error_category(error.value, InvalidInputError, ValueError)


def test_unknown_load_error_passes_through(monkeypatch):
    # only cryptography's known errors are PyPDFForm's
    def load(data, password):
        msg = "unexpected"
        raise ValueError(msg)

    monkeypatch.setattr(signing.pkcs12, "load_key_and_certificates", load)

    with pytest.raises(ValueError, match="^unexpected$") as error:
        load_digital_id(b"", None, "signature")

    assert not isinstance(error.value, InvalidInputError)


def test_digital_id_forgets_key():
    key = make_key()
    data = make_digital_id(key, make_certificate(key, "Jane Roe"))

    with load_digital_id(data, None, "signature") as identity:
        pass

    assert identity.name == "Jane Roe"
    with pytest.raises(InvalidOperationError) as error:
        identity.sign(MIXED)
    assert str(error.value) == (
        "The digital ID can't sign after its `with` statement ends."
    )
    assert_error_category(error.value, InvalidOperationError, ValueError)


def test_digital_id_forgets_key_after_error():
    key = make_key()
    data = make_digital_id(key, make_certificate(key, "Jane Roe"))

    identity = load_digital_id(data, None, "signature")
    with pytest.raises(KeyError), identity:
        raise KeyError

    with pytest.raises(InvalidOperationError):
        identity.sign(MIXED)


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
    key = make_key()
    name = x509.Name([x509.NameAttribute(oid, value) for oid, value in subject])
    data = make_digital_id(key, make_certificate(key, name))

    with load_digital_id(data, None, "signature") as identity:
        assert identity.name == expected


@pytest.mark.parametrize(
    "password", [PASSWORD, PASSWORD.encode(), None], ids=["text", "bytes", "none"]
)
def test_digital_signature_hides_secrets(tmp_path, password):
    path = tmp_path / "secret-signer.p12"
    obj = DigitalSignature(path, password=password)

    assert repr(obj) == "DigitalSignature(<redacted>)"
    assert str(obj) == "DigitalSignature(<redacted>)"
    assert (
        f"{obj!r} {obj}" == "DigitalSignature(<redacted>) DigitalSignature(<redacted>)"
    )
    assert not hasattr(obj, "__dict__")


@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_digital_signature_rejects_pickling(protocol):
    obj = DigitalSignature(b"data", password=PASSWORD)

    with pytest.raises(InvalidInputError) as error:
        pickle.dumps({"signature": obj}, protocol=protocol)

    assert str(error.value) == (
        "A DigitalSignature can't be pickled, since it holds a digital ID and "
        "its password."
    )
    assert_error_category(error.value, InvalidInputError, TypeError)
    assert_hides_secrets(error.value, PASSWORD, b"data")


def test_digital_signature_copies_are_itself():
    obj = DigitalSignature(b"data", password=PASSWORD)

    assert copy.copy(obj) is obj
    assert copy.deepcopy({"signature": obj})["signature"] is obj


@pytest.mark.parametrize(
    ("arguments", "builtin", "message"),
    [
        (
            {"source": 1},
            TypeError,
            (
                "DigitalSignature argument 'source' must be bytes, a file path, or a "
                "readable file object, not int."
            ),
        ),
        (
            {"source": b"data", "password": 1},
            TypeError,
            (
                "DigitalSignature argument 'password' must be text, bytes or None, "
                "not int."
            ),
        ),
        (
            {"source": b"data", "password": bytearray(b"secret")},
            TypeError,
            (
                "DigitalSignature argument 'password' must be text, bytes or None, "
                "not bytearray."
            ),
        ),
        (
            {"source": b"data", "password": "secret-\ud800"},
            ValueError,
            "DigitalSignature argument 'password' can't be encoded as UTF-8.",
        ),
    ],
    ids=["source", "password", "password-bytearray", "password-surrogate"],
)
def test_reject_digital_signature(arguments, builtin, message):
    source = arguments.pop("source")

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(source, **arguments)

    assert str(error.value) == message
    assert_error_category(error.value, InvalidInputError, builtin)
    # the encoding error, which holds the password, isn't kept
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert_hides_secrets(error.value, "secret")


def test_reject_missing_digital_id(tmp_path):
    path = tmp_path / "missing.p12"

    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(path, password=PASSWORD).load("signature")

    assert str(error.value).startswith("Signature field 'signature': [Errno 2]")
    assert isinstance(error.value, FileNotFoundError)
    assert isinstance(error.value.__cause__, FileNotFoundError)
    assert_hides_secrets(error.value, PASSWORD)


def test_reject_text_reader_digital_id():
    with pytest.raises(InvalidInputError) as error:
        DigitalSignature(StringIO("text")).load("signature")

    assert str(error.value) == (
        "Signature field 'signature': the digital ID must give bytes when read, "
        "not str."
    )
    assert_error_category(error.value, InvalidInputError, TypeError)
