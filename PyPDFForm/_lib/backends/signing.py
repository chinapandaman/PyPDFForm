"""
Load digital IDs from PKCS#12 data and sign data with them.

This is the only module that imports cryptography. `load_digital_id` reads
one RSA private key, its certificate and the certificates that issued it, and
checks that they can sign. The `DigitalId` it gives makes detached PKCS #7
signatures: DER-encoded CMS objects that sign data with SHA-256 and RSA
PKCS #1 v1.5 and don't contain the data.

A signature holds the time of the computer's clock when it was made, which
isn't a trusted timestamp. This module doesn't check whether the certificate
is trusted or revoked, and doesn't ask a timestamp service, a remote signer or
a hardware key.

cryptography's modules for keys, certificates and PKCS are imported on first
use, so importing PyPDFForm doesn't load them for a program that never signs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm

from ..core.errors import (
    InvalidInputError,
    InvalidInputValueError,
    InvalidOperationValueError,
    translate,
)

if TYPE_CHECKING:
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes

# the sizes of the RSA keys that sign, in bits
MIN_KEY_SIZE = 2048
MAX_KEY_SIZE = 4096

# PyPDFForm's messages for cryptography's errors when it loads a digital ID,
# by cryptography's message, which isn't shown: for data that isn't PKCS#12,
# such as an image, and for a wrong or missing password or damaged data
_LOAD_ERRORS = {
    "Could not deserialize PKCS12 data": (
        "Cannot parse the {described} as PKCS#12. "
        "To draw an image, enable `draw_on_page`."
    ),
    "Invalid password or PKCS12 data": (
        "Cannot unlock the {described}. Check the ID and password."
    ),
}
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S UTC"
# the bytes that a signature takes besides its certificates, the name of the
# signer's issuer and the RSA signature, with room to spare: cryptography 50
# and 51 take 293 for the structure, the algorithms, the signer's serial
# number of up to 20 bytes and the signed attributes
_SIGNATURE_OVERHEAD = 1024


class DigitalId:
    """
    A digital ID that `load_digital_id` loaded: an RSA private key, its
    certificate and the certificates that issued it.

    Use it in a `with` statement, which forgets the private key when it ends,
    so the key doesn't outlive the signing. Only the name of the
    certificate's subject, and the signatures it makes, are for other code.

    Attributes:
        name (str | None): The common name of the certificate's subject, or
            None when it has none.
        signature_size (int): The most bytes that a signature it makes can
            take, to reserve room for it.
    """

    __slots__ = ("_certificate", "_intermediates", "_key", "name", "signature_size")

    def __init__(
        self,
        key: rsa.RSAPrivateKey,
        certificate: x509.Certificate,
        intermediates: list[x509.Certificate],
    ) -> None:
        """
        Holds a private key, its certificate and the certificates that issued it.

        Args:
            key (rsa.RSAPrivateKey): The private key.
            certificate (x509.Certificate): Its certificate.
            intermediates (list[x509.Certificate]): The certificates of the
                intermediate certificate authorities that issued it, starting
                with its issuer, without the root.
        """
        from cryptography.hazmat.primitives.serialization import Encoding  # pylint: disable=import-outside-toplevel

        super().__init__()
        self._key: rsa.RSAPrivateKey | None = key
        self._certificate = certificate
        self._intermediates = intermediates
        self.name = _get_common_name(certificate)
        self.signature_size = (
            sum(
                len(each.public_bytes(Encoding.DER))
                for each in (certificate, *intermediates)
            )
            + len(certificate.issuer.public_bytes())
            + (key.key_size + 7) // 8
            + _SIGNATURE_OVERHEAD
        )

    def __enter__(self) -> DigitalId:
        """
        Starts using the digital ID.

        Returns:
            DigitalId: The digital ID.
        """
        return self

    def __exit__(self, *_exc_info: object) -> None:
        """
        Forgets the private key, whether the block succeeded or not.

        Args:
            *_exc_info (object): The type, value and traceback of the error
                that ended the block, which isn't handled, or three Nones.
        """
        self._key = None

    def sign(self, data: bytes) -> bytes:
        """
        Makes a detached signature of data.

        The signature is a DER-encoded CMS object that signs the data as it
        is, without changing its line endings, with SHA-256 and RSA PKCS #1
        v1.5. It holds the certificate and the intermediate certificates but
        not the data, and the time of the computer's clock as its signing
        time, which isn't a trusted timestamp.

        Args:
            data (bytes): The data to sign.

        Returns:
            bytes: The signature.

        Raises:
            InvalidOperationError: If the `with` statement has ended. It is
                also a `ValueError`.
        """
        from cryptography.hazmat.primitives import hashes  # pylint: disable=import-outside-toplevel
        from cryptography.hazmat.primitives.asymmetric import padding  # pylint: disable=import-outside-toplevel
        from cryptography.hazmat.primitives.serialization import Encoding, pkcs7  # pylint: disable=import-outside-toplevel

        if self._key is None:
            msg = "The digital ID can't sign after its `with` statement ends."
            raise InvalidOperationValueError(msg)

        builder = (
            pkcs7.PKCS7SignatureBuilder()
            .set_data(data)
            .add_signer(
                self._certificate,
                self._key,
                hashes.SHA256(),
                rsa_padding=padding.PKCS1v15(),
            )
        )
        for certificate in self._intermediates:
            builder = builder.add_certificate(certificate)
        return builder.sign(
            Encoding.DER,
            [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary],
        )


def load_digital_id(data: bytes, password: bytes | None, described: str) -> DigitalId:
    """
    Loads a digital ID from PKCS#12 data and checks that it can sign.

    The ID needs an RSA private key of 2048 to 4096 bits and its certificate.
    When the certificate has a key usage, it must include digital signatures
    or nonrepudiation, and the current time must be within its validity. The
    intermediate certificates are those of the ID's other certificates that
    issued the certificate, one after the other, checked by their signatures;
    a self-signed root and unrelated certificates are left out. cryptography
    warns about a certificate whose serial number isn't positive, which a
    later version won't load; the warning isn't suppressed.

    Args:
        data (bytes): The PKCS#12 data, such as a `.p12` or `.pfx` file.
        password (bytes | None): Its password, or None for an ID without one.
        described (str): The digital ID, for errors, such as `digital ID for
            signature field 'signature'`.

    Returns:
        DigitalId: The digital ID, to use in a `with` statement.

    Raises:
        InvalidInputError: If the password has a NUL character or isn't
            UTF-8, the data isn't PKCS#12, it can't be unlocked, such as with
            a wrong or missing password, or the ID can't sign, such as for a
            certificate whose extensions can't be read. It is also a
            `ValueError`. When cryptography couldn't read the data or the
            extensions, its error is the cause.
    """
    from cryptography.hazmat.primitives.serialization import pkcs12  # pylint: disable=import-outside-toplevel

    _check_password(password, described)
    try:
        private_key, certificate, others = pkcs12.load_key_and_certificates(
            data, password
        )
    except ValueError as error:
        message = _LOAD_ERRORS.get(str(error))
        if message is None:
            raise
        msg = message.format(described=described)
        raise translate(InvalidInputError, error, msg) from error

    if private_key is None:
        msg = f"The {described} has no private key."
        raise InvalidInputValueError(msg)
    if certificate is None:
        msg = f"The {described} has no certificate for its private key."
        raise InvalidInputValueError(msg)
    rsa_key = _check_key(private_key, f"The {described}")
    if rsa_key.public_key() != certificate.public_key():
        msg = f"The certificate of the {described} doesn't match its private key."
        raise InvalidInputValueError(msg)
    _check_certificate(certificate, f"The certificate of the {described}")

    return DigitalId(rsa_key, certificate, _get_intermediates(certificate, others))


def _check_password(password: bytes | None, described: str) -> None:
    """
    Checks that cryptography can take a password, before it gets it.

    cryptography reads a password as UTF-8 text. For a NUL character, it
    panics and prints the password's bytes before Python can handle the
    error, and for bytes that aren't UTF-8, it raises a `TypeError` that
    doesn't say what is wrong. The error for bytes that aren't UTF-8 has no
    cause or context, since the decoding error holds the password.

    Args:
        password (bytes | None): The password, or None for no password.
        described (str): The digital ID, for errors.

    Raises:
        InvalidInputError: If the password has a NUL character or isn't
            UTF-8. It is also a `ValueError`.
    """
    if password is None:
        return
    if b"\0" in password:
        msg = f"The password for the {described} can't contain a NUL character."
        raise InvalidInputValueError(msg)
    try:
        password.decode("utf-8")
        decodable = True
    except UnicodeDecodeError:
        decodable = False
    # raised outside the except clause, so the decoding error isn't its context
    if not decodable:
        msg = f"The password for the {described} isn't valid UTF-8."
        raise InvalidInputValueError(msg)


def _check_key(private_key: PrivateKeyTypes, subject: str) -> rsa.RSAPrivateKey:
    """
    Checks that a private key is an RSA key that can sign.

    Args:
        private_key (PrivateKeyTypes): The key.
        subject (str): The digital ID, for errors.

    Returns:
        rsa.RSAPrivateKey: The key.

    Raises:
        InvalidInputError: If it isn't an RSA key of 2048 to 4096 bits. It is
            also a `ValueError`.
    """
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey  # pylint: disable=import-outside-toplevel

    sizes = f"PyPDFForm signs with RSA keys of {MIN_KEY_SIZE} to {MAX_KEY_SIZE} bits."
    if not isinstance(private_key, RSAPrivateKey):
        msg = f"{subject} doesn't have an RSA key. {sizes}"
        raise InvalidInputValueError(msg)
    if not MIN_KEY_SIZE <= private_key.key_size <= MAX_KEY_SIZE:
        msg = f"{subject} has a {private_key.key_size}-bit RSA key. {sizes}"
        raise InvalidInputValueError(msg)

    return private_key


def _check_certificate(certificate: x509.Certificate, subject: str) -> None:
    """
    Checks that a certificate allows signing now.

    Args:
        certificate (x509.Certificate): The certificate.
        subject (str): The certificate, for errors.

    Raises:
        InvalidInputError: If its extensions can't be read, which has the
            error cryptography raised as its cause, its key usage includes
            neither digital signatures nor nonrepudiation, or the current
            time isn't within its validity. It is also a `ValueError`.
    """
    from cryptography.x509 import (  # pylint: disable=import-outside-toplevel
        DuplicateExtension,
        ExtensionNotFound,
        KeyUsage,
        UnsupportedGeneralNameType,
    )

    # cryptography reads the extensions when they are first used. Besides
    # a ValueError, it raises its own errors for an extension that is there
    # twice or a general name type it doesn't support, such as an x400Address
    # or EDIPartyName, a TypeError for an empty TLS Feature, and, before
    # cryptography 51, a KeyError for an unknown TLS feature. Since these
    # aren't all ValueErrors, the error is an InvalidInputValueError raised
    # from them, not one that `translate` gives of their class
    try:
        extensions = certificate.extensions
    except (
        KeyError,
        TypeError,
        ValueError,
        DuplicateExtension,
        UnsupportedGeneralNameType,
    ) as error:
        msg = f"{subject} has extensions that can't be read."
        raise InvalidInputValueError(msg) from error
    try:
        usage = extensions.get_extension_for_class(KeyUsage).value
    except ExtensionNotFound:
        usage = None
    if usage is not None and not (usage.digital_signature or usage.content_commitment):
        msg = f"{subject} doesn't allow digital signatures."
        raise InvalidInputValueError(msg)

    now = datetime.now(UTC)
    if now < certificate.not_valid_before_utc:
        when = certificate.not_valid_before_utc.strftime(_DATE_FORMAT)
        msg = f"{subject} isn't valid until {when}."
        raise InvalidInputValueError(msg)
    if now > certificate.not_valid_after_utc:
        when = certificate.not_valid_after_utc.strftime(_DATE_FORMAT)
        msg = f"{subject} expired on {when}."
        raise InvalidInputValueError(msg)


def _get_intermediates(
    certificate: x509.Certificate, others: list[x509.Certificate]
) -> list[x509.Certificate]:
    """
    Gives the intermediate certificates that issued a certificate.

    Starting with the certificate, each next one is the first of the others
    that isn't self-signed, whose subject is its issuer and whose key signed
    it. A certificate that names itself as its issuer but that another key
    signed, such as a certificate authority's new key certified by its old
    one, is an intermediate. The chain stops at a self-signed certificate,
    which is left out as a root, when no other certificate issued the last
    one, or before a certificate it already has.

    Args:
        certificate (x509.Certificate): The certificate.
        others (list[x509.Certificate]): The other certificates of the ID.

    Returns:
        list[x509.Certificate]: The intermediate certificates, starting with
            the certificate's issuer.
    """
    if _is_issuer(certificate, certificate):
        return []
    candidates = [
        each for each in others if each != certificate and not _is_issuer(each, each)
    ]
    chain: list[x509.Certificate] = []
    current = certificate
    while True:
        issuer = next(
            (
                each
                for each in candidates
                if each not in chain and _is_issuer(each, current)
            ),
            None,
        )
        if issuer is None:
            return chain
        chain.append(issuer)
        current = issuer


def _is_issuer(issuer: x509.Certificate, certificate: x509.Certificate) -> bool:
    """
    Checks whether a certificate issued another one.

    A certificate that issued itself is self-signed.

    Args:
        issuer (x509.Certificate): The certificate that may have issued it.
        certificate (x509.Certificate): The certificate.

    Returns:
        bool: Whether the issuer's subject is the certificate's issuer and its
            key signed the certificate.
    """
    if issuer.subject != certificate.issuer:
        return False
    try:
        certificate.verify_directly_issued_by(issuer)
    except (InvalidSignature, TypeError, UnsupportedAlgorithm, ValueError):
        return False

    return True


def _get_common_name(certificate: x509.Certificate) -> str | None:
    """
    Gives the common name of a certificate's subject.

    Args:
        certificate (x509.Certificate): The certificate.

    Returns:
        str | None: The last common name of the subject, which is the most
            specific, or None when it has none or it is empty.
    """
    from cryptography.x509.oid import NameOID  # pylint: disable=import-outside-toplevel

    names = certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if not names:
        return None
    value = names[-1].value
    return value if isinstance(value, str) and value else None
