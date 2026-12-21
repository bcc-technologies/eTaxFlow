"""Public DGII receiver/auth endpoints (/fe/*).

Fail-closed by default: when ``ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS`` and
``ETAXFLOW_DGII_CERTIFIED_INBOUND_ACTIVE`` are not BOTH True, every route
returns HTTP 503 JSON without reading ``request.body``, touching the database,
or executing XML parsing.

When explicitly enabled (certification / production):
- ``GET  /fe/autenticacion/api/semilla`` issues a single-use cryptographic
  ``<SemillaModel>`` XML backed by Django cache.
- ``POST /fe/autenticacion/api/validacioncertificado`` verifies XMLDSig on the
  signed ``<SemillaModel>``, consumes the seed atomically (anti-replay), and
  returns a cached Bearer token (``token``, ``expira``, ``expedido``).
- ``POST /fe/recepcion/api/ecf`` and ``POST /fe/aprobacioncomercial/api/ecf``
  enforce per-IP rate limiting (429), optional Bearer auth (401 when
  ``ETAXFLOW_DGII_INBOUND_REQUIRE_AUTH=true``), Content-Type allowlist (415),
  body-size cap (413), XXE-safe root check (400), XMLDSig verification (422),
  and redacted ``AuditEvent`` recording. On ``/fe/recepcion/api/ecf``, when
  ``SIGNING_ENABLED=true`` and routing fields are present, returns a
  cryptographically signed DGII ``<ARECF>`` XML acknowledgment.
"""

from __future__ import annotations

import hashlib

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from audit.services import record_audit_event
from ecf.dgii.inbound_auth import (
    InboundAuthError,
    extract_ecf_routing_fields,
    issue_inbound_semilla,
    validate_signed_semilla_and_issue_token,
    verify_inbound_bearer_token,
)
from ecf.dgii.receiver import build_disabled_receiver_response, identify_xml_root
from ecf.dgii.security import (
    check_inbound_rate_limit,
    extract_xml_payload,
    get_client_ip,
    validate_content_type,
)
from ecf.dgii.xml_messages.arecf import ARECFPayload, build_arecf_xml
from ecf.signing import SignerError, get_configured_signer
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


def _rate_limit_response(request: HttpRequest, *, scope: str) -> HttpResponse | None:
    client_ip = get_client_ip(request)
    limit = int(getattr(settings, "ETAXFLOW_DGII_INBOUND_RATE_LIMIT_PER_MIN", 60))
    allowed, retry_after = check_inbound_rate_limit(
        client_ip,
        limit_per_min=limit,
        scope=scope,
    )
    if not allowed:
        resp = JsonResponse(
            {"status": "RATE_LIMITED", "retry_after_seconds": retry_after},
            status=429,
        )
        resp["Retry-After"] = str(retry_after)
        return resp
    return None


def _try_build_signed_arecf_response(
    *,
    xml_bytes: bytes,
    sig_valid: bool,
) -> HttpResponse | None:
    """Return a signed <ARECF> XML HttpResponse when signing is enabled and fields exist."""
    if not getattr(settings, "SIGNING_ENABLED", False):
        return None

    fields = extract_ecf_routing_fields(xml_bytes)
    rnc_emisor = fields.get("RNCEmisor", "")
    rnc_comprador = fields.get("RNCComprador") or str(
        getattr(settings, "ETAXFLOW_RECEIVER_RNC", "") or ""
    ).strip()
    encf = fields.get("eNCF", "")
    if not (rnc_emisor and rnc_comprador and encf):
        return None

    estado = "0" if sig_valid else "1"
    motivo = None if sig_valid else "2"  # 2 = Error en firma digital / integridad
    arecf_unsigned = build_arecf_xml(
        ARECFPayload(
            rnc_emisor=rnc_emisor,
            rnc_comprador=rnc_comprador,
            encf=encf,
            estado=estado,
            codigo_motivo_no_recibido=motivo,
        )
    )
    try:
        signer = get_configured_signer()
        signed = signer.sign_xml(arecf_unsigned)
    except SignerError:
        return None

    response = HttpResponse(
        signed.signed_xml_bytes,
        status=200,
        content_type="application/xml; charset=utf-8",
    )
    response["X-eTaxFlow-ARECF-Estado"] = estado
    response["X-eTaxFlow-Security-Code"] = signed.security_code
    return response


def _handle_inbound_xml_endpoint(
    request: HttpRequest,
    *,
    expected_root: str,
    endpoint_label: str,
    emit_signed_arecf: bool = False,
) -> HttpResponse:
    if not _endpoints_enabled():
        # Intentionally ignore request.body — no XML parse, no auth, no persistence.
        return _disabled_response()

    if request.method != "POST":
        return JsonResponse(
            {"status": "METHOD_NOT_ALLOWED", "allowed_methods": ["POST"]},
            status=405,
        )

    rl_resp = _rate_limit_response(request, scope=endpoint_label)
    if rl_resp is not None:
        return rl_resp

    token_meta = None
    if getattr(settings, "ETAXFLOW_DGII_INBOUND_REQUIRE_AUTH", False):
        auth_ok, token_meta = verify_inbound_bearer_token(request)
        if not auth_ok:
            resp = JsonResponse({"status": "UNAUTHORIZED"}, status=401)
            resp["WWW-Authenticate"] = "Bearer"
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

    arecf_response = (
        _try_build_signed_arecf_response(xml_bytes=xml_bytes, sig_valid=sig_valid)
        if emit_signed_arecf
        else None
    )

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
            "arecf_signed_returned": arecf_response is not None,
            "authenticated_token": token_meta is not None,
            "certificate_fingerprint": (
                cert_meta.fingerprint_sha256 if cert_meta is not None else None
            ),
        },
    )

    if arecf_response is not None:
        return arecf_response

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
        emit_signed_arecf=True,
    )


@csrf_exempt
@require_http_methods(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def dgii_aprobacion_comercial_ecf(request: HttpRequest) -> HttpResponse:
    """Endpoint for /fe/aprobacioncomercial/api/ecf."""
    return _handle_inbound_xml_endpoint(
        request,
        expected_root="ACECF",
        endpoint_label="aprobacion_comercial",
        emit_signed_arecf=False,
    )


@csrf_exempt
@require_http_methods(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def dgii_autenticacion_semilla(request: HttpRequest) -> HttpResponse:
    """Endpoint for /fe/autenticacion/api/semilla."""
    if not _endpoints_enabled():
        return _disabled_response()

    if request.method != "GET":
        return JsonResponse(
            {"status": "METHOD_NOT_ALLOWED", "allowed_methods": ["GET"]},
            status=405,
        )

    rl_resp = _rate_limit_response(request, scope="autenticacion_semilla")
    if rl_resp is not None:
        return rl_resp

    ttl = int(getattr(settings, "ETAXFLOW_DGII_INBOUND_SEED_TTL_SECONDS", 300))
    seed = issue_inbound_semilla(ttl_seconds=ttl)
    record_audit_event(
        event_type="dgii_inbound_semilla_issued",
        entity_type="DGIIInboundAuth",
        message="Issued single-use DGII authentication seed.",
        metadata={
            "seed_sha256_prefix": seed.seed_sha256[:16],
            "ttl_seconds": ttl,
            "expires_at": seed.expires_at.isoformat(),
        },
    )
    return HttpResponse(
        seed.xml_bytes,
        status=200,
        content_type="application/xml; charset=utf-8",
    )


@csrf_exempt
@require_http_methods(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
def dgii_autenticacion_validacioncertificado(request: HttpRequest) -> HttpResponse:
    """Endpoint for /fe/autenticacion/api/validacioncertificado."""
    if not _endpoints_enabled():
        return _disabled_response()

    if request.method != "POST":
        return JsonResponse(
            {"status": "METHOD_NOT_ALLOWED", "allowed_methods": ["POST"]},
            status=405,
        )

    rl_resp = _rate_limit_response(request, scope="autenticacion_validacion")
    if rl_resp is not None:
        return rl_resp

    allowed_cts = str(
        getattr(settings, "ETAXFLOW_DGII_INBOUND_ALLOWED_CONTENT_TYPES", "application/xml,text/xml")
    ).split(",")
    if not validate_content_type(request.content_type, allowed_cts):
        return JsonResponse({"status": "UNSUPPORTED_MEDIA_TYPE"}, status=415)

    max_bytes = int(getattr(settings, "ETAXFLOW_DGII_INBOUND_MAX_BODY_BYTES", 1048576))
    xml_bytes, err_status, err_code = extract_xml_payload(request, max_body_bytes=max_bytes)
    if err_status is not None or xml_bytes is None:
        return JsonResponse({"status": err_code}, status=err_status or 400)

    token_ttl = int(getattr(settings, "ETAXFLOW_DGII_INBOUND_TOKEN_TTL_SECONDS", 3600))
    try:
        token_result = validate_signed_semilla_and_issue_token(
            xml_bytes,
            token_ttl_seconds=token_ttl,
        )
    except InboundAuthError as exc:
        record_audit_event(
            event_type="dgii_inbound_auth_failed",
            entity_type="DGIIInboundAuth",
            message=f"Inbound certificate validation failed: {exc.code}",
            metadata={
                "error_code": exc.code,
                "status_code": exc.status_code,
            },
        )
        return JsonResponse(
            {"status": exc.code, "detail": exc.detail},
            status=exc.status_code,
        )

    record_audit_event(
        event_type="dgii_inbound_token_issued",
        entity_type="DGIIInboundAuth",
        message="Issued DGII inbound Bearer token after signed seed validation.",
        metadata={
            "token_sha256_prefix": token_result.token_sha256[:16],
            "certificate_fingerprint": token_result.certificate_fingerprint,
            "expira": token_result.expira.isoformat(),
        },
    )
    return JsonResponse(
        {
            "token": token_result.token,
            "expira": token_result.expira.isoformat(),
            "expedido": token_result.expedido.isoformat(),
        },
        status=200,
    )
