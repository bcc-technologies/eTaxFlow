"""DGII inbound receiver authentication (Semilla -> signed Semilla -> Bearer token)
and safe routing-field extraction for ARECF acknowledgments.

All seeds are single-use (consumed atomically via Django cache) and tokens are
stored solely by SHA-256 hash so raw secrets never appear in audit logs or
persistent storage.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from django.core.cache import cache
from django.http import HttpRequest
from lxml import etree

from ecf.signing.xmldsig import verify_xml_enveloped

SEED_CACHE_PREFIX = "dgii:inbound_seed:"
SEED_USED_PREFIX = "dgii:inbound_seed_used:"
TOKEN_CACHE_PREFIX = "dgii:inbound_token:"


class InboundAuthError(Exception):
    """Structured error raised during inbound seed/certificate/token validation."""

    def __init__(self, code: str, *, status_code: int = 401, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.status_code = status_code
        self.detail = detail or code


@dataclass(frozen=True)
class InboundSeedResult:
    xml_bytes: bytes
    seed_sha256: str
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class InboundTokenResult:
    token: str
    token_sha256: str
    expedido: datetime
    expira: datetime
    certificate_fingerprint: str


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        huge_tree=False,
        dtd_validation=False,
        load_dtd=False,
    )


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def issue_inbound_semilla(*, ttl_seconds: int = 300) -> InboundSeedResult:
    """Generate a single-use cryptographic seed and render DGII <SemillaModel> XML."""
    ttl = max(30, int(ttl_seconds))
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=ttl)

    seed_value = secrets.token_urlsafe(32)
    seed_sha256 = _sha256_text(seed_value)
    cache.set(
        f"{SEED_CACHE_PREFIX}{seed_sha256}",
        {
            "issued_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
        },
        timeout=ttl,
    )

    root = etree.Element("SemillaModel")
    valor_el = etree.SubElement(root, "valor")
    valor_el.text = seed_value
    fecha_el = etree.SubElement(root, "fecha")
    fecha_el.text = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    xml_bytes = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    return InboundSeedResult(
        xml_bytes=xml_bytes,
        seed_sha256=seed_sha256,
        issued_at=now,
        expires_at=expires_at,
    )


def validate_signed_semilla_and_issue_token(
    xml_bytes: bytes,
    *,
    token_ttl_seconds: int = 3600,
) -> InboundTokenResult:
    """Verify XMLDSig on <SemillaModel>, consume single-use seed, and issue Bearer token."""
    sig_valid, cert_meta, sig_reason = verify_xml_enveloped(xml_bytes, check_expiry=True)
    if not sig_valid or cert_meta is None:
        raise InboundAuthError(
            "INVALID_SIGNATURE",
            status_code=422,
            detail=sig_reason,
        )

    try:
        root = etree.fromstring(xml_bytes, parser=_safe_xml_parser())
    except etree.XMLSyntaxError as exc:
        raise InboundAuthError("INVALID_XML", status_code=400, detail="Malformed XML") from exc

    if _local_tag(root.tag) != "SemillaModel":
        raise InboundAuthError(
            "INVALID_DOCUMENT_ROOT",
            status_code=400,
            detail=f"Expected SemillaModel, got {_local_tag(root.tag)}",
        )

    seed_value = ""
    for child in root:
        if _local_tag(child.tag).lower() == "valor" and child.text:
            seed_value = child.text.strip()
            break

    if not seed_value:
        raise InboundAuthError(
            "MISSING_SEED_VALUE",
            status_code=400,
            detail="SemillaModel is missing <valor>.",
        )

    seed_sha256 = _sha256_text(seed_value)
    seed_key = f"{SEED_CACHE_PREFIX}{seed_sha256}"
    used_key = f"{SEED_USED_PREFIX}{seed_sha256}"

    # Single-use anti-replay check: atomically claim the used sentinel before accepting.
    seed_record = cache.get(seed_key)
    if seed_record is None or not cache.add(used_key, 1, timeout=max(600, int(token_ttl_seconds))):
        raise InboundAuthError(
            "INVALID_OR_REPLAYED_SEED",
            status_code=401,
            detail="Seed is unknown, expired, or already consumed.",
        )
    cache.delete(seed_key)

    ttl = max(60, int(token_ttl_seconds))
    now = datetime.now(timezone.utc)
    expira = now + timedelta(seconds=ttl)
    token = secrets.token_urlsafe(48)
    token_sha256 = _sha256_text(token)

    cache.set(
        f"{TOKEN_CACHE_PREFIX}{token_sha256}",
        {
            "certificate_fingerprint": cert_meta.fingerprint_sha256,
            "expedido": now.isoformat(),
            "expira": expira.isoformat(),
        },
        timeout=ttl,
    )

    return InboundTokenResult(
        token=token,
        token_sha256=token_sha256,
        expedido=now,
        expira=expira,
        certificate_fingerprint=cert_meta.fingerprint_sha256,
    )


def verify_inbound_bearer_token(request: HttpRequest) -> tuple[bool, dict[str, Any] | None]:
    """Validate Authorization: Bearer <token> against the inbound token cache."""
    auth_header = (request.META.get("HTTP_AUTHORIZATION") or "").strip()
    if not auth_header:
        return False, None
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False, None
    raw_token = parts[1].strip()
    if not raw_token:
        return False, None
    record = cache.get(f"{TOKEN_CACHE_PREFIX}{_sha256_text(raw_token)}")
    if not isinstance(record, dict):
        return False, None
    return True, record


def extract_ecf_routing_fields(xml_bytes: bytes) -> dict[str, str]:
    """Safely extract RNCEmisor, RNCComprador, eNCF, and TipoeCF from an <ECF> payload."""
    try:
        root = etree.fromstring(xml_bytes, parser=_safe_xml_parser())
    except etree.XMLSyntaxError:
        return {}

    wanted = {"RNCEmisor", "RNCComprador", "eNCF", "TipoeCF"}
    found: dict[str, str] = {}
    for node in root.iter():
        tag = _local_tag(node.tag)
        if tag in wanted and tag not in found and node.text and node.text.strip():
            found[tag] = node.text.strip()
            if len(found) == len(wanted):
                break
    return found
