"""DGII service-contract, signing placeholder, and lab-toggle configuration builder.

All defaults remain mock/disabled/non-production until explicitly approved.
"""

from __future__ import annotations

import os
from typing import Any

from etaxflow.config.env import env_bool, env_int


def build_dgii_settings(*, debug: bool) -> dict[str, Any]:
    """Return DGII, signing placeholder, and lab visibility settings."""
    return {
        # XML/DGII signing placeholders (never override Django's SIGNING_BACKEND).
        "SIGNING_MODE": os.getenv("SIGNING_MODE", "DISABLED"),
        "ETAXFLOW_SIGNING_BACKEND": os.getenv("SIGNING_BACKEND", "NONE"),
        "SIGNING_ENABLED": env_bool("SIGNING_ENABLED", "false"),
        "SIGNING_ALLOW_TEST_ONLY": env_bool("SIGNING_ALLOW_TEST_ONLY", "false"),
        "SIGNING_CERT_PATH": os.getenv("SIGNING_CERT_PATH", ""),
        "SIGNING_KEY_PATH": os.getenv("SIGNING_KEY_PATH", ""),
        "SIGNING_PASS_ENV_VAR": os.getenv("SIGNING_PASS_ENV_VAR", ""),
        # DGII service-contract placeholders (mock/offline only; no live HTTP transport).
        "DGII_ENVIRONMENT": os.getenv("DGII_ENVIRONMENT", "MOCK"),
        "DGII_SOFTWARE_NAME": os.getenv("DGII_SOFTWARE_NAME", "eTaxFlow"),
        "DGII_SOFTWARE_VERSION": os.getenv("DGII_SOFTWARE_VERSION", "MVP"),
        "DGII_SOFTWARE_TYPE": os.getenv("DGII_SOFTWARE_TYPE", "INTERNAL"),
        "DGII_URL_RECEPCION": os.getenv("DGII_URL_RECEPCION", ""),
        "DGII_URL_APROBACION_COMERCIAL": os.getenv("DGII_URL_APROBACION_COMERCIAL", ""),
        "DGII_URL_AUTENTICACION": os.getenv("DGII_URL_AUTENTICACION", ""),
        "DGII_LIVE_TRANSPORT_ENABLED": env_bool("DGII_LIVE_TRANSPORT_ENABLED", "false"),
        # Pre-certification endpoint design placeholders (disabled by default).
        "ETAXFLOW_SOFTWARE_NAME": os.getenv("ETAXFLOW_SOFTWARE_NAME", "eTaxFlow"),
        "ETAXFLOW_SOFTWARE_VERSION": os.getenv("ETAXFLOW_SOFTWARE_VERSION", "0.1.0"),
        "ETAXFLOW_SOFTWARE_TYPE": os.getenv("ETAXFLOW_SOFTWARE_TYPE", "PROPIO"),
        "ETAXFLOW_PUBLIC_BASE_URL": os.getenv("ETAXFLOW_PUBLIC_BASE_URL", ""),
        "ETAXFLOW_DGII_RECEPCION_PATH": os.getenv(
            "ETAXFLOW_DGII_RECEPCION_PATH", "/fe/recepcion/api/ecf"
        ),
        "ETAXFLOW_DGII_APROBACION_COMERCIAL_PATH": os.getenv(
            "ETAXFLOW_DGII_APROBACION_COMERCIAL_PATH", "/fe/aprobacioncomercial/api/ecf"
        ),
        "ETAXFLOW_DGII_AUTENTICACION_PATH_TEMPLATE": os.getenv(
            "ETAXFLOW_DGII_AUTENTICACION_PATH_TEMPLATE",
            "/fe/autenticacion/api/[semilla]validacioncertificado",
        ),
        "ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS": env_bool(
            "ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS", "false"
        ),
        # Dual-key gate: active inbound processing requires BOTH flags explicitly enabled.
        "ETAXFLOW_DGII_CERTIFIED_INBOUND_ACTIVE": env_bool(
            "ETAXFLOW_DGII_CERTIFIED_INBOUND_ACTIVE", "false"
        ),
        # Inbound security policy placeholders (CONFIGURED_PLACEHOLDER != ENFORCED).
        "ETAXFLOW_DGII_INBOUND_MAX_BODY_BYTES": env_int(
            "ETAXFLOW_DGII_INBOUND_MAX_BODY_BYTES", "1048576"
        ),
        "ETAXFLOW_DGII_INBOUND_ALLOWED_CONTENT_TYPES": os.getenv(
            "ETAXFLOW_DGII_INBOUND_ALLOWED_CONTENT_TYPES",
            "application/xml,text/xml",
        ),
        "ETAXFLOW_DGII_INBOUND_RATE_LIMIT_POLICY": os.getenv(
            "ETAXFLOW_DGII_INBOUND_RATE_LIMIT_POLICY", "NOT_IMPLEMENTED"
        ),
        "ETAXFLOW_DGII_INBOUND_RATE_LIMIT_PER_MIN": env_int(
            "ETAXFLOW_DGII_INBOUND_RATE_LIMIT_PER_MIN", "60"
        ),
        "ETAXFLOW_DGII_INBOUND_REQUIRE_AUTH": env_bool(
            "ETAXFLOW_DGII_INBOUND_REQUIRE_AUTH", "false"
        ),
        "ETAXFLOW_DGII_INBOUND_SEED_TTL_SECONDS": env_int(
            "ETAXFLOW_DGII_INBOUND_SEED_TTL_SECONDS", "300"
        ),
        "ETAXFLOW_DGII_INBOUND_TOKEN_TTL_SECONDS": env_int(
            "ETAXFLOW_DGII_INBOUND_TOKEN_TTL_SECONDS", "3600"
        ),
        "ETAXFLOW_RECEIVER_RNC": os.getenv("ETAXFLOW_RECEIVER_RNC", ""),
        "ETAXFLOW_DGII_LOG_RAW_XML": env_bool("ETAXFLOW_DGII_LOG_RAW_XML", "false"),
        "ETAXFLOW_DGII_STORE_RAW_XML_DEFAULT": env_bool(
            "ETAXFLOW_DGII_STORE_RAW_XML_DEFAULT", "false"
        ),
        # Hide non-production lab models from Django Admin in staging/production by default.
        "ETAXFLOW_ENABLE_LAB_ADMIN": env_bool(
            "ETAXFLOW_ENABLE_LAB_ADMIN", "true" if debug else "false"
        ),
    }
