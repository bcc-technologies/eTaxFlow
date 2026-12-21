"""Fail-closed XMLDSig signer backends (Disabled, PKCS#12, PEM, Ephemeral Test)."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from django.conf import settings

from .base import (
    CertificateMetadata,
    SignedXMLResult,
    SignerBackend,
    SignerError,
    SigningDisabledError,
)
from .xmldsig import certificate_to_metadata, sign_xml_enveloped

ALLOWED_LIVE_SIGNING_MODES = frozenset({"PRE_CERTIFICATION", "CERTIFICATION", "PRODUCTION"})


def _read_passphrase_from_env(env_var_name: str) -> bytes | None:
    """Read optional key passphrase strictly from an indirect env var reference."""
    name = (env_var_name or "").strip()
    if not name:
        return None
    raw = os.getenv(name, "")
    if not raw:
        raise SignerError(
            f"Configured signing passphrase environment variable {name!r} is empty or unset."
        )
    return raw.encode("utf-8")


class DisabledSignerBackend:
    """Default fail-closed backend when signing is not explicitly enabled."""

    backend_name = "NONE"

    def get_certificate_metadata(self) -> CertificateMetadata:
        raise SigningDisabledError(
            "XMLDSig signing is disabled. Enable SIGNING_ENABLED=true with an approved backend."
        )

    def sign_xml(self, xml_bytes: bytes) -> SignedXMLResult:
        raise SigningDisabledError(
            "XMLDSig signing is disabled. Enable SIGNING_ENABLED=true with an approved backend."
        )


class PKCS12FileSignerBackend:
    """Loads an RSA key + X.509 certificate from an external .p12/.pfx keystore file."""

    backend_name = "PKCS12_FILE"

    def __init__(
        self,
        *,
        cert_path: str | Path,
        passphrase_env_var: str = "",
        allow_expired: bool = False,
    ):
        self._path = Path(cert_path)
        self._passphrase_env_var = passphrase_env_var
        self._allow_expired = allow_expired
        self._private_key: rsa.RSAPrivateKey | None = None
        self._certificate: x509.Certificate | None = None

    def _load(self) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
        if self._private_key is not None and self._certificate is not None:
            return self._private_key, self._certificate
        if not self._path.is_file():
            raise SignerError("Configured PKCS#12 keystore file does not exist.")
        passphrase = _read_passphrase_from_env(self._passphrase_env_var)
        try:
            private_key, cert, _ = pkcs12.load_key_and_certificates(
                self._path.read_bytes(),
                passphrase,
            )
        except Exception as exc:
            # Never echo file paths or passphrases in exception messages.
            raise SignerError("Failed to unlock PKCS#12 keystore.") from exc
        if not isinstance(private_key, rsa.RSAPrivateKey) or cert is None:
            raise SignerError("PKCS#12 keystore must contain an RSA private key and X.509 certificate.")
        self._private_key = private_key
        self._certificate = cert
        return private_key, cert

    def get_certificate_metadata(self) -> CertificateMetadata:
        _, cert = self._load()
        return certificate_to_metadata(cert)

    def sign_xml(self, xml_bytes: bytes) -> SignedXMLResult:
        key, cert = self._load()
        return sign_xml_enveloped(
            xml_bytes,
            private_key=key,
            certificate=cert,
            allow_expired=self._allow_expired,
        )


class PEMFileSignerBackend:
    """Loads an RSA private key and X.509 certificate from separate external PEM files."""

    backend_name = "PEM_FILE"

    def __init__(
        self,
        *,
        cert_path: str | Path,
        key_path: str | Path,
        passphrase_env_var: str = "",
        allow_expired: bool = False,
    ):
        self._cert_path = Path(cert_path)
        self._key_path = Path(key_path)
        self._passphrase_env_var = passphrase_env_var
        self._allow_expired = allow_expired
        self._private_key: rsa.RSAPrivateKey | None = None
        self._certificate: x509.Certificate | None = None

    def _load(self) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
        if self._private_key is not None and self._certificate is not None:
            return self._private_key, self._certificate
        if not self._cert_path.is_file() or not self._key_path.is_file():
            raise SignerError("Configured PEM certificate or key file does not exist.")
        passphrase = _read_passphrase_from_env(self._passphrase_env_var)
        try:
            cert = x509.load_pem_x509_certificate(self._cert_path.read_bytes())
            key = serialization.load_pem_private_key(
                self._key_path.read_bytes(),
                password=passphrase,
            )
        except Exception as exc:
            raise SignerError("Failed to load PEM certificate/key material.") from exc
        if not isinstance(key, rsa.RSAPrivateKey):
            raise SignerError("PEM key must be an RSA private key.")
        self._private_key = key
        self._certificate = cert
        return key, cert

    def get_certificate_metadata(self) -> CertificateMetadata:
        _, cert = self._load()
        return certificate_to_metadata(cert)

    def sign_xml(self, xml_bytes: bytes) -> SignedXMLResult:
        key, cert = self._load()
        return sign_xml_enveloped(
            xml_bytes,
            private_key=key,
            certificate=cert,
            allow_expired=self._allow_expired,
        )


class EphemeralTestSignerBackend:
    """In-memory 2048-bit RSA signer for automated tests and local dry-runs only."""

    backend_name = "EPHEMERAL_TEST_ONLY"

    def __init__(self, *, common_name: str = "eTaxFlow TEST ONLY", valid_days: int = 1):
        now = datetime.now(timezone.utc)
        self._private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, common_name)]
        )
        self._certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(self._private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=valid_days))
            .sign(self._private_key, hashes.SHA256())
        )

    def get_certificate_metadata(self) -> CertificateMetadata:
        return certificate_to_metadata(self._certificate)

    def sign_xml(self, xml_bytes: bytes) -> SignedXMLResult:
        return sign_xml_enveloped(
            xml_bytes,
            private_key=self._private_key,
            certificate=self._certificate,
        )


def get_configured_signer() -> SignerBackend:
    """Return the active SignerBackend from Django settings (strictly fail-closed)."""
    if not getattr(settings, "SIGNING_ENABLED", False):
        return DisabledSignerBackend()

    mode = str(getattr(settings, "SIGNING_MODE", "DISABLED")).strip().upper()
    backend = str(getattr(settings, "ETAXFLOW_SIGNING_BACKEND", "NONE")).strip().upper()
    cert_path = str(getattr(settings, "SIGNING_CERT_PATH", "")).strip()
    key_path = str(getattr(settings, "SIGNING_KEY_PATH", "")).strip()
    pass_env_var = str(getattr(settings, "SIGNING_PASS_ENV_VAR", "")).strip()

    if backend == "EPHEMERAL_TEST_ONLY":
        if not getattr(settings, "SIGNING_ALLOW_TEST_ONLY", False):
            raise SigningDisabledError(
                "EPHEMERAL_TEST_ONLY signer requires SIGNING_ALLOW_TEST_ONLY=true."
            )
        return EphemeralTestSignerBackend()

    if mode not in ALLOWED_LIVE_SIGNING_MODES:
        raise SigningDisabledError(
            f"SIGNING_MODE={mode!r} does not permit live signing; expected one of "
            f"{sorted(ALLOWED_LIVE_SIGNING_MODES)}."
        )

    if backend == "PKCS12_FILE":
        if not cert_path:
            raise SignerError("SIGNING_CERT_PATH is required for PKCS12_FILE backend.")
        return PKCS12FileSignerBackend(
            cert_path=cert_path,
            passphrase_env_var=pass_env_var,
        )

    if backend == "PEM_FILE":
        if not cert_path or not key_path:
            raise SignerError("SIGNING_CERT_PATH and SIGNING_KEY_PATH are required for PEM_FILE backend.")
        return PEMFileSignerBackend(
            cert_path=cert_path,
            key_path=key_path,
            passphrase_env_var=pass_env_var,
        )

    raise SigningDisabledError(f"Unsupported or disabled SIGNING_BACKEND={backend!r}.")
