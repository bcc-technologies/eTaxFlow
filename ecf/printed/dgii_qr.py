"""Official DGII QR verification URL builder and vector PDF QR renderer.

Supports both:
- ``ConsultaTimbre`` (standard e-CF: 31, 33, 34, 41..47, and Tipo 32 >= RD$250,000)
- ``ConsultaTimbreFC`` (RFCE / Tipo 32 Factura de Consumo < RD$250,000)

Vector QR drawing emits native PDF rectangle operators (``re f``) using
pure-Python ``segno``, requiring zero image/C-library dependencies.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from urllib.parse import quote, urlencode

import segno

DGII_QR_BASE_URLS: dict[str, str] = {
    "MOCK": "https://ecf.dgii.gov.do/testecf",
    "DEV": "https://ecf.dgii.gov.do/testecf",
    "PRE_CERTIFICATION": "https://ecf.dgii.gov.do/testecf",
    "TESTECF": "https://ecf.dgii.gov.do/testecf",
    "CERTIFICATION": "https://ecf.dgii.gov.do/certecf",
    "CERTECF": "https://ecf.dgii.gov.do/certecf",
    "PRODUCTION": "https://ecf.dgii.gov.do/ecf",
    "ECF": "https://ecf.dgii.gov.do/ecf",
}


def build_dgii_qr_url(
    *,
    rnc_emisor: str,
    encf: str,
    monto_total: Decimal,
    codigo_seguridad: str,
    rnc_comprador: str | None = None,
    fecha_emision: date | None = None,
    fecha_firma: datetime | None = None,
    is_rfce: bool = False,
    environment: str = "CERTIFICATION",
) -> str:
    """Build the DGII ConsultaTimbre / ConsultaTimbreFC verification URL."""
    env_key = (environment or "CERTIFICATION").strip().upper()
    base_url = DGII_QR_BASE_URLS.get(env_key)
    if base_url is None:
        raise ValueError(
            f"Unsupported DGII QR environment={environment!r}; "
            f"expected one of {sorted(DGII_QR_BASE_URLS)}."
        )

    sec = (codigo_seguridad or "").strip()
    if len(sec) != 6:
        raise ValueError("DGII QR requires a 6-character CodigoSeguridad.")
    if not (rnc_emisor or "").strip():
        raise ValueError("DGII QR requires rnc_emisor.")
    if not (encf or "").strip():
        raise ValueError("DGII QR requires encf.")

    monto_str = f"{Decimal(monto_total):.2f}"

    if is_rfce:
        params = [
            ("RncEmisor", rnc_emisor.strip()),
            ("ENCF", encf.strip()),
            ("MontoTotal", monto_str),
            ("CodigoSeguridad", sec),
        ]
        return f"{base_url}/ConsultaTimbreFC?{urlencode(params, quote_via=quote)}"

    if fecha_emision is None:
        raise ValueError("Standard DGII ConsultaTimbre QR requires fecha_emision.")
    if fecha_firma is None:
        raise ValueError("Standard DGII ConsultaTimbre QR requires fecha_firma.")

    params = [("RncEmisor", rnc_emisor.strip())]
    if (rnc_comprador or "").strip():
        params.append(("RncComprador", rnc_comprador.strip()))
    params.extend(
        [
            ("ENCF", encf.strip()),
            ("FechaEmision", fecha_emision.strftime("%d-%m-%Y")),
            ("MontoTotal", monto_str),
            ("FechaFirma", fecha_firma.strftime("%d-%m-%Y %H:%M:%S")),
            ("CodigoSeguridad", sec),
        ]
    )
    return f"{base_url}/ConsultaTimbre?{urlencode(params, quote_via=quote)}"


def render_qr_pdf_commands(
    data: str,
    *,
    origin_x: float = 430.0,
    origin_y: float = 640.0,
    size_pt: float = 115.0,
    quiet_zone: int = 2,
) -> bytes:
    """Render an ISO/IEC 18004 QR code as crisp vector PDF path operators."""
    if not data:
        raise ValueError("QR payload data must be non-empty.")

    qr = segno.make(data, error="m")
    matrix = [list(row) for row in qr.matrix]
    n = len(matrix)
    total_modules = n + (2 * quiet_zone)
    module_size = size_pt / float(total_modules)

    commands = [
        b"q",
        # White quiet-zone background rectangle.
        b"1 g",
        f"{origin_x:.2f} {origin_y:.2f} {size_pt:.2f} {size_pt:.2f} re f".encode("ascii"),
        # Dark QR modules.
        b"0 g",
    ]

    for row_idx, row in enumerate(matrix):
        # PDF Y-axis grows upward; flip row index so top of QR is at origin_y + size_pt.
        y = origin_y + size_pt - ((row_idx + quiet_zone + 1) * module_size)
        for col_idx, bit in enumerate(row):
            if bit:
                x = origin_x + ((col_idx + quiet_zone) * module_size)
                commands.append(
                    f"{x:.2f} {y:.2f} {module_size:.2f} {module_size:.2f} re f".encode("ascii")
                )

    commands.append(b"Q")
    return b"\n".join(commands) + b"\n"
