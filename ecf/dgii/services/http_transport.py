"""Fail-closed HTTP transport implementing DGIIServiceTransport (Semilla/Token + e-CF).

This client NEVER sends traffic unless:
1. ``configuration.live_transport_enabled`` is explicitly ``True``;
2. ``configuration.environment`` is in ``{"PRE_CERTIFICATION", "CERTIFICATION", "PRODUCTION"}``;
3. Explicit ``https://`` URLs are provided; and
4. A valid ``SignerBackend`` is supplied to sign authentication semillas.

Tokens are cached in Django's cache backend with a safety margin before expiry.
Secrets, bearer tokens, and raw XML payloads are never written into exceptions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from django.core.cache import cache

from ecf.dgii.services.contracts import (
    AuthenticationRequest,
    AuthenticationResult,
    CommercialApprovalResult,
    DGIIServiceConfiguration,
    ReceiptAcknowledgmentResult,
    ReceptionRequest,
    ReceptionResult,
    StatusResult,
)
from ecf.signing.base import SignerBackend

ALLOWED_LIVE_ENVIRONMENTS = frozenset({"PRE_CERTIFICATION", "CERTIFICATION", "PRODUCTION"})

_DGII_STATUS_MAP = {
    "aceptado": "ACCEPTED",
    "aceptado condicional": "ACCEPTED_CONDITIONAL",
    "rechazado": "REJECTED",
    "en proceso": "IN_PROCESS",
    "recibido": "SENT",
}


class DGIITransportError(RuntimeError):
    """Base error for DGII HTTP transport failures (redacted, no secrets)."""

    def __init__(self, message: str, *, code: str = "DGII_TRANSPORT_ERROR", retryable: bool = True):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class DGIITransportDisabledError(DGIITransportError):
    """Raised when live transport is attempted while disabled or misconfigured."""

    def __init__(self, message: str):
        super().__init__(message, code="DGII_TRANSPORT_DISABLED", retryable=False)


class DGIIAuthenticationError(DGIITransportError):
    """Raised when Semilla/Token exchange with DGII fails."""

    def __init__(self, message: str, *, retryable: bool = True):
        super().__init__(message, code="DGII_AUTH_FAILED", retryable=retryable)


def _require_https_url(url: str, label: str) -> str:
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        raise DGIITransportDisabledError(f"Missing required HTTPS URL for {label}.")
    if not cleaned.startswith("https://"):
        raise DGIITransportDisabledError(f"{label} must use https:// (got non-HTTPS scheme).")
    return cleaned


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _normalize_dgii_status(raw_status: str | None) -> str:
    key = (raw_status or "").strip().lower()
    return _DGII_STATUS_MAP.get(key, "ERROR" if key else "IN_PROCESS")


class HttpDGIITransport:
    """Real HTTPS transport for DGII e-CF APIs with cached Semilla/Token auth."""

    def __init__(
        self,
        *,
        configuration: DGIIServiceConfiguration,
        signer: SignerBackend,
        url_consulta_resultado: str = "",
        timeout_seconds: float = 30.0,
        http_transport: httpx.BaseTransport | None = None,
        token_cache_margin_seconds: int = 60,
    ):
        if not configuration.live_transport_enabled:
            raise DGIITransportDisabledError(
                "HttpDGIITransport requires configuration.live_transport_enabled=True."
            )
        if configuration.environment not in ALLOWED_LIVE_ENVIRONMENTS:
            raise DGIITransportDisabledError(
                f"HttpDGIITransport refuses environment={configuration.environment!r}; "
                f"expected one of {sorted(ALLOWED_LIVE_ENVIRONMENTS)}."
            )
        self.configuration = configuration
        self.signer = signer
        self._auth_base = _require_https_url(configuration.url_autenticacion, "url_autenticacion")
        self._reception_url = _require_https_url(configuration.url_recepcion, "url_recepcion")
        self._approval_url = (
            _require_https_url(configuration.url_aprobacion_comercial, "url_aprobacion_comercial")
            if configuration.url_aprobacion_comercial
            else ""
        )
        self._status_url = (
            _require_https_url(url_consulta_resultado, "url_consulta_resultado")
            if url_consulta_resultado
            else f"{self._reception_url}/consultaresultado"
        )
        self._timeout = timeout_seconds
        self._http_transport = http_transport
        self._token_cache_margin = max(10, int(token_cache_margin_seconds))

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._timeout,
            verify=True,
            follow_redirects=False,
            transport=self._http_transport,
            headers={
                "Accept": "application/json, application/xml",
                "User-Agent": (
                    f"{self.configuration.software_name}/"
                    f"{self.configuration.software_version}"
                ),
            },
        )

    def _token_cache_key(self) -> str:
        cert_meta = self.signer.get_certificate_metadata()
        return f"dgii:auth_token:{self.configuration.environment}:{cert_meta.fingerprint_sha256[:16]}"

    def _get_bearer_token(self) -> str:
        result = self.authenticate(
            AuthenticationRequest(
                software_name=self.configuration.software_name,
                software_version=self.configuration.software_version,
                software_type=self.configuration.software_type,
            )
        )
        return result.access_token

    def authenticate(self, request: AuthenticationRequest) -> AuthenticationResult:
        """Perform DGII Semilla -> XMLDSig Sign -> ValidarSemilla -> Bearer Token exchange."""
        cache_key = self._token_cache_key()
        cached = cache.get(cache_key)
        if isinstance(cached, dict) and cached.get("token"):
            return AuthenticationResult(
                access_token=cached["token"],
                expires_at=cached.get("expires_at"),
                mock=False,
                message="Reused cached DGII authentication token.",
            )

        semilla_url = (
            self._auth_base
            if self._auth_base.endswith("/semilla")
            else f"{self._auth_base}/api/autenticacion/semilla"
        )
        validate_url = (
            self._auth_base.rsplit("/semilla", 1)[0] + "/validarsemilla"
            if self._auth_base.endswith("/semilla")
            else f"{self._auth_base}/api/autenticacion/validarsemilla"
        )

        try:
            with self._client() as client:
                seed_resp = client.get(semilla_url)
                if seed_resp.status_code != 200 or not seed_resp.content:
                    raise DGIIAuthenticationError(
                        f"DGII semilla fetch failed with HTTP {seed_resp.status_code}.",
                        retryable=seed_resp.status_code >= 500 or seed_resp.status_code == 429,
                    )

                signed_seed = self.signer.sign_xml(seed_resp.content)
                token_resp = client.post(
                    validate_url,
                    files={"xml": ("semilla.xml", signed_seed.signed_xml_bytes, "text/xml")},
                )
        except httpx.HTTPError as exc:
            raise DGIIAuthenticationError(
                f"DGII authentication network failure: {type(exc).__name__}",
                retryable=True,
            ) from exc

        if token_resp.status_code != 200:
            raise DGIIAuthenticationError(
                f"DGII validarsemilla rejected signed seed with HTTP {token_resp.status_code}.",
                retryable=token_resp.status_code >= 500 or token_resp.status_code == 429,
            )

        try:
            payload: dict[str, Any] = token_resp.json()
        except ValueError as exc:
            raise DGIIAuthenticationError("DGII validarsemilla returned non-JSON body.", retryable=False) from exc

        token = str(payload.get("token") or "").strip()
        if not token:
            raise DGIIAuthenticationError("DGII validarsemilla response missing token.", retryable=False)

        expires_at = _parse_iso_datetime(payload.get("expira") or payload.get("expiracion"))
        now = datetime.now(timezone.utc)
        if expires_at is not None:
            ttl = max(30, int((expires_at - now).total_seconds()) - self._token_cache_margin)
        else:
            expires_at = now + timedelta(minutes=55)
            ttl = 55 * 60

        cache.set(cache_key, {"token": token, "expires_at": expires_at}, timeout=ttl)
        return AuthenticationResult(
            access_token=token,
            expires_at=expires_at,
            mock=False,
            message="Authenticated with DGII via signed Semilla.",
        )

    def submit_reception(self, request: ReceptionRequest) -> ReceptionResult:
        """Submit signed e-CF XML bytes via multipart upload to DGII reception endpoint."""
        if not request.xml_bytes:
            raise DGIITransportError("Reception requires non-empty signed XML bytes.", retryable=False)

        token = self._get_bearer_token()
        filename = f"{request.invoice_internal_code}.xml"
        try:
            with self._client() as client:
                resp = client.post(
                    self._reception_url,
                    headers={"Authorization": f"Bearer {token}"},
                    files={"xml": (filename, request.xml_bytes, "text/xml")},
                )
        except httpx.HTTPError as exc:
            raise DGIITransportError(
                f"DGII reception network failure: {type(exc).__name__}",
                code="DGII_RECEPTION_NETWORK_ERROR",
                retryable=True,
            ) from exc

        if resp.status_code not in {200, 201, 202}:
            raise DGIITransportError(
                f"DGII reception returned HTTP {resp.status_code}.",
                code=f"DGII_HTTP_{resp.status_code}",
                retryable=resp.status_code >= 500 or resp.status_code == 429,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise DGIITransportError(
                "DGII reception returned non-JSON body.",
                code="DGII_INVALID_RESPONSE",
                retryable=False,
            ) from exc

        track_id = str(payload.get("trackId") or payload.get("track_id") or "").strip()
        if not track_id:
            raise DGIITransportError(
                "DGII reception response missing trackId.",
                code="DGII_MISSING_TRACK_ID",
                retryable=False,
            )
        return ReceptionResult(
            track_id=track_id,
            status=_normalize_dgii_status(payload.get("estado") or "Recibido"),
            message=str(payload.get("mensaje") or "Submitted to DGII."),
            mock=False,
        )

    def consult_status(self, track_id: str) -> StatusResult:
        """Query DGII processing status for an existing TrackId."""
        if not (track_id or "").strip():
            raise DGIITransportError("track_id is required.", retryable=False)

        token = self._get_bearer_token()
        try:
            with self._client() as client:
                resp = client.get(
                    self._status_url,
                    headers={"Authorization": f"Bearer {token}"},
                    params={"trackid": track_id.strip()},
                )
        except httpx.HTTPError as exc:
            raise DGIITransportError(
                f"DGII status query network failure: {type(exc).__name__}",
                code="DGII_STATUS_NETWORK_ERROR",
                retryable=True,
            ) from exc

        if resp.status_code != 200:
            raise DGIITransportError(
                f"DGII status consultation returned HTTP {resp.status_code}.",
                code=f"DGII_HTTP_{resp.status_code}",
                retryable=resp.status_code >= 500 or resp.status_code == 429,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise DGIITransportError("DGII status returned non-JSON body.", retryable=False) from exc

        raw_status = payload.get("estado") or payload.get("status")
        mensajes = payload.get("mensajes")
        if isinstance(mensajes, list):
            msg = "; ".join(
                str(item.get("valor") or item) if isinstance(item, dict) else str(item)
                for item in mensajes
            )
        else:
            msg = str(payload.get("mensaje") or "")
        return StatusResult(
            track_id=track_id.strip(),
            status=_normalize_dgii_status(raw_status),
            status_message=msg,
            mock=False,
        )

    def commercial_approval(
        self,
        track_id: str,
        *,
        approved: bool,
        reason: str = "",
        signed_acecf_bytes: bytes | None = None,
    ) -> CommercialApprovalResult:
        """Submit signed ACECF XML to DGII commercial approval endpoint."""
        if not self._approval_url:
            raise DGIITransportDisabledError("url_aprobacion_comercial is not configured.")
        if not signed_acecf_bytes:
            raise DGIITransportError(
                "commercial_approval requires signed_acecf_bytes for live DGII submission.",
                retryable=False,
            )
        token = self._get_bearer_token()
        try:
            with self._client() as client:
                resp = client.post(
                    self._approval_url,
                    headers={"Authorization": f"Bearer {token}"},
                    files={"xml": (f"acecf-{track_id}.xml", signed_acecf_bytes, "text/xml")},
                )
        except httpx.HTTPError as exc:
            raise DGIITransportError(
                f"DGII commercial approval network failure: {type(exc).__name__}",
                retryable=True,
            ) from exc
        if resp.status_code not in {200, 201, 202}:
            raise DGIITransportError(
                f"DGII commercial approval returned HTTP {resp.status_code}.",
                retryable=resp.status_code >= 500 or resp.status_code == 429,
            )
        payload = resp.json() if resp.content else {}
        return CommercialApprovalResult(
            track_id=track_id,
            status=_normalize_dgii_status(payload.get("estado") or "Aceptado"),
            approved=approved,
            message=str(payload.get("mensaje") or reason),
            mock=False,
        )

    def acknowledge_receipt(
        self,
        track_id: str,
        *,
        signed_arecf_bytes: bytes | None = None,
    ) -> ReceiptAcknowledgmentResult:
        """Return structured receipt acknowledgment confirmation (ARECF is returned on inbound reception)."""
        if not signed_arecf_bytes:
            raise DGIITransportError(
                "acknowledge_receipt requires signed_arecf_bytes.",
                retryable=False,
            )
        return ReceiptAcknowledgmentResult(
            track_id=track_id,
            acknowledged=True,
            status="ACKNOWLEDGED",
            message="Signed ARECF prepared for inbound receipt acknowledgment.",
            mock=False,
        )
