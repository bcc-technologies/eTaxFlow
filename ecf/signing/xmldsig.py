"""Enveloped XMLDSig (RSA-SHA256 + SHA-256 + Exclusive C14N) built on lxml + cryptography.

Produces and verifies enveloped signatures matching the DGII e-CF profile:
- CanonicalizationMethod: ``http://www.w3.org/2001/10/xml-exc-c14n#``
- SignatureMethod: ``http://www.w3.org/2001/04/xmldsig-more#rsa-sha256``
- Reference ``URI=""`` with transforms: enveloped-signature + exc-c14n
- DigestMethod: ``http://www.w3.org/2001/04/xmlenc#sha256``
- KeyInfo/X509Data/X509Certificate (DER base64)

No external ``openssl`` subprocess is required; all operations run in-process
with hardened XXE-safe XML parsing.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timezone

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from lxml import etree

from .base import CertificateMetadata, SignedXMLResult, SignerError

XMLDSIG_NS = "http://www.w3.org/2000/09/xmldsig#"
DS = f"{{{XMLDSIG_NS}}}"
EXCLUSIVE_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
ENVELOPED_SIGNATURE = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"


def _safe_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        huge_tree=False,
        dtd_validation=False,
        load_dtd=False,
    )


def _canonicalize(element: etree._Element) -> bytes:
    return etree.tostring(element, method="c14n", exclusive=True, with_comments=False)


def _text(element: etree._Element | None) -> str:
    return (element.text or "").strip() if element is not None else ""


def certificate_to_metadata(cert: x509.Certificate) -> CertificateMetadata:
    """Extract non-sensitive metadata from an X.509 certificate."""
    return CertificateMetadata(
        subject=cert.subject.rfc4514_string(),
        issuer=cert.issuer.rfc4514_string(),
        serial_number=format(cert.serial_number, "x"),
        fingerprint_sha256=cert.fingerprint(hashes.SHA256()).hex(),
        not_valid_before=cert.not_valid_before_utc,
        not_valid_after=cert.not_valid_after_utc,
    )


def _strip_signature(root: etree._Element) -> etree._Element:
    copied = etree.fromstring(etree.tostring(root), parser=_safe_parser())
    for candidate in copied.findall(f"{DS}Signature"):
        copied.remove(candidate)
    return copied


def sign_xml_enveloped(
    xml_bytes: bytes,
    *,
    private_key: rsa.RSAPrivateKey,
    certificate: x509.Certificate,
    allow_expired: bool = False,
) -> SignedXMLResult:
    """Attach a real enveloped RSA-SHA256 XMLDSig element to well-formed XML bytes."""
    if not isinstance(private_key, rsa.RSAPrivateKey):
        raise SignerError("DGII XMLDSig requires an RSA private key.")

    meta = certificate_to_metadata(certificate)
    if meta.is_expired and not allow_expired:
        raise SignerError(
            f"Refusing to sign with expired/not-yet-valid certificate "
            f"(fingerprint={meta.fingerprint_sha256[:16]})."
        )

    try:
        root = etree.fromstring(xml_bytes, parser=_safe_parser())
    except (etree.XMLSyntaxError, TypeError, ValueError) as exc:
        raise SignerError("XMLDSig signing requires well-formed XML bytes.") from exc

    if root.find(f"{DS}Signature") is not None:
        raise SignerError("Refusing to sign XML that already contains a Signature element.")

    digest_b64 = base64.b64encode(hashlib.sha256(_canonicalize(root)).digest()).decode("ascii")

    signature = etree.Element(f"{DS}Signature", nsmap={"ds": XMLDSIG_NS})
    signed_info = etree.SubElement(signature, f"{DS}SignedInfo")
    etree.SubElement(signed_info, f"{DS}CanonicalizationMethod", Algorithm=EXCLUSIVE_C14N)
    etree.SubElement(signed_info, f"{DS}SignatureMethod", Algorithm=RSA_SHA256)
    reference = etree.SubElement(signed_info, f"{DS}Reference", URI="")
    transforms = etree.SubElement(reference, f"{DS}Transforms")
    etree.SubElement(transforms, f"{DS}Transform", Algorithm=ENVELOPED_SIGNATURE)
    etree.SubElement(transforms, f"{DS}Transform", Algorithm=EXCLUSIVE_C14N)
    etree.SubElement(reference, f"{DS}DigestMethod", Algorithm=SHA256)
    etree.SubElement(reference, f"{DS}DigestValue").text = digest_b64

    signed_info_c14n = _canonicalize(signed_info)
    sig_raw = private_key.sign(
        signed_info_c14n,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    sig_b64 = base64.b64encode(sig_raw).decode("ascii")
    etree.SubElement(signature, f"{DS}SignatureValue").text = sig_b64

    cert_der = certificate.public_bytes(serialization.Encoding.DER)
    key_info = etree.SubElement(signature, f"{DS}KeyInfo")
    x509_data = etree.SubElement(key_info, f"{DS}X509Data")
    etree.SubElement(x509_data, f"{DS}X509Certificate").text = base64.b64encode(
        cert_der
    ).decode("ascii")

    root.append(signature)
    signed_bytes = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    return SignedXMLResult(
        signed_xml_bytes=signed_bytes,
        signed_sha256=hashlib.sha256(signed_bytes).hexdigest(),
        certificate_fingerprint_sha256=meta.fingerprint_sha256,
        signature_algorithm=RSA_SHA256,
        digest_algorithm=SHA256,
        signed_at=datetime.now(timezone.utc),
        security_code=sig_b64[:6],
    )


def verify_xml_enveloped(
    xml_bytes: bytes,
    *,
    check_expiry: bool = False,
) -> tuple[bool, CertificateMetadata | None, str]:
    """Cryptographically verify an enveloped RSA-SHA256 XMLDSig document.

    Returns ``(is_valid, certificate_metadata, reason)``.
    """
    try:
        root = etree.fromstring(xml_bytes, parser=_safe_parser())
    except (etree.XMLSyntaxError, TypeError, ValueError):
        return False, None, "INVALID_XML"

    signature = root.find(f"{DS}Signature")
    if signature is None:
        return False, None, "SIGNATURE_MISSING"

    signed_info = signature.find(f"{DS}SignedInfo")
    if signed_info is None:
        return False, None, "SIGNED_INFO_MISSING"

    sig_method = signed_info.find(f"{DS}SignatureMethod")
    if sig_method is None or sig_method.get("Algorithm") != RSA_SHA256:
        return False, None, "UNSUPPORTED_SIGNATURE_ALGORITHM"

    reference = signed_info.find(f"{DS}Reference")
    if reference is None or reference.get("URI") != "":
        return False, None, "INVALID_REFERENCE_URI"

    digest_method = reference.find(f"{DS}DigestMethod")
    if digest_method is None or digest_method.get("Algorithm") != SHA256:
        return False, None, "UNSUPPORTED_DIGEST_ALGORITHM"

    expected_digest = _text(reference.find(f"{DS}DigestValue"))
    actual_digest = base64.b64encode(
        hashlib.sha256(_canonicalize(_strip_signature(root))).digest()
    ).decode("ascii")
    if not expected_digest or expected_digest != actual_digest:
        return False, None, "DIGEST_MISMATCH"

    sig_b64 = _text(signature.find(f"{DS}SignatureValue"))
    cert_b64 = _text(signature.find(f"{DS}KeyInfo/{DS}X509Data/{DS}X509Certificate"))
    if not sig_b64 or not cert_b64:
        return False, None, "SIGNATURE_OR_CERTIFICATE_MISSING"

    try:
        sig_raw = base64.b64decode(sig_b64, validate=True)
        cert_der = base64.b64decode(cert_b64, validate=True)
        cert = x509.load_der_x509_certificate(cert_der)
    except Exception:
        return False, None, "MALFORMED_SIGNATURE_OR_CERTIFICATE"

    meta = certificate_to_metadata(cert)
    if check_expiry and meta.is_expired:
        return False, meta, "CERTIFICATE_EXPIRED"

    public_key = cert.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey):
        return False, meta, "UNSUPPORTED_PUBLIC_KEY_TYPE"

    try:
        public_key.verify(
            sig_raw,
            _canonicalize(signed_info),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature:
        return False, meta, "INVALID_CRYPTOGRAPHIC_SIGNATURE"

    return True, meta, "VALID"


def extract_security_code(signed_xml_bytes: bytes) -> str:
    """Extract the 6-character DGII CodigoSeguridad prefix from SignatureValue."""
    try:
        root = etree.fromstring(signed_xml_bytes, parser=_safe_parser())
    except (etree.XMLSyntaxError, TypeError, ValueError) as exc:
        raise SignerError("Cannot extract security code from invalid XML.") from exc
    sig_val = _text(root.find(f"{DS}Signature/{DS}SignatureValue"))
    if len(sig_val) < 6:
        raise SignerError("Signed XML does not contain a valid SignatureValue.")
    return sig_val[:6]
