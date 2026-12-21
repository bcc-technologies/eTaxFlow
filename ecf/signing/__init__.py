"""XMLDSig signing and verification package for DGII e-CF preparation.

Fail-closed by default: production signing requires explicit configuration
(``SIGNING_ENABLED=true``, an approved backend, and certificate custody outside
the repository and database).
"""

from .backends import (
    DisabledSignerBackend,
    EphemeralTestSignerBackend,
    PEMFileSignerBackend,
    PKCS12FileSignerBackend,
    get_configured_signer,
)
from .base import (
    CertificateMetadata,
    SignatureVerificationError,
    SignedXMLResult,
    SignerBackend,
    SignerError,
    SigningDisabledError,
)
from .xmldsig import (
    extract_security_code,
    sign_xml_enveloped,
    verify_xml_enveloped,
)

__all__ = [
    "CertificateMetadata",
    "DisabledSignerBackend",
    "EphemeralTestSignerBackend",
    "PEMFileSignerBackend",
    "PKCS12FileSignerBackend",
    "SignatureVerificationError",
    "SignedXMLResult",
    "SignerBackend",
    "SignerError",
    "SigningDisabledError",
    "extract_security_code",
    "get_configured_signer",
    "sign_xml_enveloped",
    "verify_xml_enveloped",
]
