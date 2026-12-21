"""Signer contracts, exceptions, and redacted metadata models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol


class SignerError(RuntimeError):
    """Base error raised when an XMLDSig signing operation fails."""


class SigningDisabledError(SignerError):
    """Raised when signing is disabled or unconfigured (fail-closed default)."""


class SignatureVerificationError(SignerError):
    """Raised when an XML signature cannot be parsed or verified."""


@dataclass(frozen=True)
class CertificateMetadata:
    """Non-sensitive X.509 certificate metadata safe for audit logs and diagnostics."""

    subject: str
    issuer: str
    serial_number: str
    fingerprint_sha256: str
    not_valid_before: datetime
    not_valid_after: datetime

    @property
    def is_expired(self) -> bool:
        now = datetime.now(timezone.utc)
        return now < self.not_valid_before or now > self.not_valid_after


@dataclass(frozen=True)
class SignedXMLResult:
    """Result returned by a SignerBackend after enveloped XMLDSig signing."""

    signed_xml_bytes: bytes
    signed_sha256: str
    certificate_fingerprint_sha256: str
    signature_algorithm: str
    digest_algorithm: str
    signed_at: datetime
    security_code: str


class SignerBackend(Protocol):
    """Protocol implemented by approved production/certification or test signers."""

    backend_name: str

    def get_certificate_metadata(self) -> CertificateMetadata:
        ...

    def sign_xml(self, xml_bytes: bytes) -> SignedXMLResult:
        ...
