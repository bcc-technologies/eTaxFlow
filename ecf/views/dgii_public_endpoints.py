"""Public DGII receiver/auth endpoints (/fe/*).

Fail-closed by default: when ``ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS`` is False
(the default), every route returns HTTP 503 JSON without reading ``request.body``,
touching the database, or executing XML parsing.

When explicitly enabled (certification / production), every POST route enforces:
1. Per-IP rate limiting (HTTP 429 + Retry-After)
2. Content-Type allowlist (HTTP 415)
3. Hard body-size cap (HTTP 413)
4. XXE-safe XML parsing + expected root tag check (HTTP 400)
5. Cryptographic XMLDSig verification via ``verify_xml_enveloped`` (HTTP 422)
6. Redacted ``AuditEvent`` recording (never logs raw XML or tokens)
"""

from __future__ import annotations

import hashlib

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from audit.services import record_audit_event
from ecf.dgii.receiver import build_disabled_receiver_response, identify_xml_root
from ecf.dgii.security import (
    check_inbound_rate_limit,
    extract_xml_payload,
    get_client_ip,
    validate_content_type,
)
from ecf.signing.xmldsig import verify_xml_enveloped


def disabled_endpoint_payload() -> dict:
    """Backward-compatible alias for disabled stub JSON."""
    return build_disabled_receiver_response()


def _endpoints_enabled() -> bool:
    return bool(
        getattr(settings, "ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS", False)
        and getattr(settings, "ETAXFLOW_DGII_CERTIFIED_INBOUND_ACTIVE", False)
    )


def _disabled_response() -> HttpResponse:
    return JsonResponse(build_disabled_receiver_response(), status=503)


def _handle_inbound_xml_endpoint(
    request: HttpRequest,
    *,
    expected_root: str,
    endpoint_label: str,
) -> HttpResponse:
    if not _endpoints_enabled():
        # Intentionally ignore request.body — no XML parse, no auth, no persistence.
        return _disabled_response()

    if request.method != "POST":
        return JsonResponse(
            {"status": "METHOD_NOT_ALLOWED", "allowed_methods": ["POST"]},
            status=405,
        )

    client_ip = get_client_ip(request)
    limit = int(getattr(settings, "ETAXFLOW_DGII_INBOUND_RATE_LIMIT_PER_MIN", 60))
    allowed, retry_after = check_inbound_rate_limit(
        client_ip,
        limit_per_min=limit,
        scope=endpoint_label,
    )
    if not allowed:
        resp = JsonResponse(
            {"status": "RATE_LIMITED", "retry_after_seconds": retry_after},
            status=429,
        )
        resp["Retry-After"] = str(retry_after)
        return resp

    allowed_cts = str(
        getattr(settings, "ETAXFLOW_DGII_INBOUND_ALLOWED_CONTENT_TYPES", "application/xml,text/xml")
    ).split(",")
    if not validate_content_type(request.content_type, allowed_cts):
        return JsonResponse({"status": "UNSUPPORTED_MEDIA_TYPE"}, status=415)

    max_bytes = int(getattr(settings, "ETAXFLOW_DGII_INBOUND_MAX_BODY_BYTES", 1048576))
    xml_bytes, err_status, err_code = extract_xml_payload(request, max_body_bytes=max_bytes)
    if err_status is not None or xml_bytes is None:
        return JsonResponse({"status": err_code}, status=err_status or 400)

    root_tag = identify_xml_root(xml_bytes)
    if root_tag != expected_root:
        return JsonResponse(
            {
                "status": "INVALID_DOCUMENT_ROOT",
                "expected_root": expected_root,
                "received_root": root_tag,
            },
            status=400,
        )

    sig_valid, cert_meta, sig_reason = verify_xml_enveloped(xml_bytes, check_expiry=True)
    payload_sha256 = hashlib.sha256(xml_bytes).hexdigest()

    record_audit_event(
        event_type=f"dgii_inbound_{endpoint_label}",
        entity_type="DGIIInbound",
        message=(
            f"Inbound {expected_root} processed on {endpoint_label}: "
            f"signature={sig_reason}"
        ),
        metadata={
            "endpoint": endpoint_label,
            "root_tag": root_tag,
            "sha256": payload_sha256,
            "size_bytes": len(xml_bytes),
            "signature_valid": sig_valid,
            "signature_reason": sig_reason,
            "certificate_fingerprint": (
                cert_meta.fingerprint_sha256 if cert_meta is not None else None
            ),
        },
    )

    if not sig_valid:
        return JsonResponse(
            {
                "status": "INVALID_SIGNATURE",
                "reason": sig_reason,
                "sha256": payload_sha256,
            },
            status=422,
        )

    return JsonResponse(
        {
            "status": "RECEIVED",
            "document_root": root_tag,
            "sha256": payload_sha256,
            "signature_verified": True,
            "certificate_fingerprint": cert_meta.fingerprint_sha256 if cert_meta else None,
        },
        status=200,
    )


@csrf_exempt
@require_http_methods(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def dgii_recepcion_ecf(request: HttpRequest) -> HttpResponse:
    """Endpoint for /fe/recepcion/api/ecf."""
    return _handle_inbound_xml_endpoint(
        request,
        expected_root="ECF",
        endpoint_label="recepcion_ecf",
    )


@csrf_exempt
@require_http_methods(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def dgii_aprobacion_comercial_ecf(request: HttpRequest) -> HttpResponse:
    """Endpoint for /fe/aprobacioncomercial/api/ecf."""
    return _handle_inbound_xml_endpoint(
        request,
        expected_root="ACECF",
        endpoint_label="aprobacion_comercial",
    )


@csrf_exempt
@require_http_methods(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def dgii_autenticacion_semilla(request: HttpRequest) -> HttpResponse:
    """Endpoint for /fe/autenticacion/api/semilla."""
    if not _endpoints_enabled():
        return _disabled_response()
    return JsonResponse(
        {
            "status": "NOT_CONFIGURED",
            "message": "Inbound emitter-side seed issuance requires approved receiver auth policy.",
        },
        status=501,
    )


@csrf_exempt
@require_http_methods(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def dgii_autenticacion_validacioncertificado(request: HttpRequest) -> HttpResponse:
    """Endpoint for /fe/autenticacion/api/validacioncertificado."""
    if not _endpoints_enabled():
        return _disabled_response()
    return JsonResponse(
        {
            "status": "NOT_CONFIGURED",
            "message": "Inbound emitter-side certificate validation requires approved receiver auth policy.",
        },
        status=501,
    )
