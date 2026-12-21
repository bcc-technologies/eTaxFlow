"""Enforced inbound security controls for DGII public endpoints (/fe/*).

Activated only when ``ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS=true``.
Enforces:
- Per-IP sliding-window rate limiting via Django cache (HTTP 429)
- Content-Type allowlist (HTTP 415)
- Hard request body size cap before full XML parsing (HTTP 413)
- Safe XML extraction from raw XML body or multipart ``xml`` upload
"""

from __future__ import annotations

import time
from typing import Iterable

from django.core.cache import cache
from django.http import HttpRequest


def get_client_ip(request: HttpRequest) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    return (request.META.get("REMOTE_ADDR") or "unknown").strip()


def check_inbound_rate_limit(
    client_ip: str,
    *,
    limit_per_min: int,
    scope: str = "fe_inbound",
) -> tuple[bool, int]:
    """Increment per-minute counter in cache. Returns ``(allowed, retry_after_seconds)``."""
    if limit_per_min <= 0:
        return True, 0
    now = int(time.time())
    bucket = now // 60
    retry_after = 60 - (now % 60)
    key = f"dgii:rl:{scope}:{client_ip}:{bucket}"
    if cache.add(key, 1, timeout=65):
        return True, 0
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=65)
        count = 1
    return count <= limit_per_min, retry_after


def validate_content_type(content_type: str | None, allowed_types: Iterable[str]) -> bool:
    """Check base MIME type against the configured allowlist (plus multipart/form-data)."""
    base = (content_type or "").split(";", 1)[0].strip().lower()
    allowed = {item.strip().lower() for item in allowed_types if item.strip()}
    allowed.add("multipart/form-data")
    return base in allowed


def extract_xml_payload(
    request: HttpRequest,
    *,
    max_body_bytes: int,
) -> tuple[bytes | None, int | None, str]:
    """Extract XML bytes safely while enforcing ``max_body_bytes``.

    Returns ``(xml_bytes, http_error_status, error_code)``.
    """
    content_length_raw = request.META.get("CONTENT_LENGTH")
    if content_length_raw:
        try:
            if int(content_length_raw) > max_body_bytes:
                return None, 413, "PAYLOAD_TOO_LARGE"
        except ValueError:
            return None, 400, "INVALID_CONTENT_LENGTH"

    content_type = (request.content_type or "").split(";", 1)[0].strip().lower()
    if content_type == "multipart/form-data":
        uploaded = request.FILES.get("xml")
        if uploaded is None:
            return None, 400, "MISSING_XML_FILE"
        if uploaded.size > max_body_bytes:
            return None, 413, "PAYLOAD_TOO_LARGE"
        data = uploaded.read(max_body_bytes + 1)
    else:
        data = request.body

    if len(data) > max_body_bytes:
        return None, 413, "PAYLOAD_TOO_LARGE"
    if not data or not data.strip():
        return None, 400, "EMPTY_XML_BODY"
    return data, None, "OK"
