"""ACECF (Aprobación Comercial de e-CF) v1.0 XML builder."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from lxml import etree

VALID_ACECF_STATES = frozenset({"1", "2"})  # 1 = Aprobado, 2 = Rechazado


@dataclass(frozen=True)
class ACECFPayload:
    rnc_emisor: str
    encf: str
    fecha_emision: date
    monto_total: Decimal
    rnc_comprador: str
    estado: str  # "1" aprobado | "2" rechazado
    detalle_motivo_rechazo: str = ""
    fecha_hora: datetime | None = None
    version: str = "1.0"


def build_acecf_xml(payload: ACECFPayload) -> bytes:
    """Build deterministic unsigned ACECF v1.0 XML ready for XMLDSig signing."""
    if not payload.rnc_emisor or not payload.rnc_emisor.strip():
        raise ValueError("ACECF requires rnc_emisor.")
    if not payload.rnc_comprador or not payload.rnc_comprador.strip():
        raise ValueError("ACECF requires rnc_comprador.")
    if not payload.encf or not payload.encf.strip():
        raise ValueError("ACECF requires encf.")
    if payload.estado not in VALID_ACECF_STATES:
        raise ValueError("ACECF estado must be '1' (aprobado) or '2' (rechazado).")
    if payload.estado == "2" and not (payload.detalle_motivo_rechazo or "").strip():
        raise ValueError("ACECF estado='2' requires detalle_motivo_rechazo.")

    ts = payload.fecha_hora or datetime.now(timezone.utc)
    root = etree.Element("ACECF")
    detail = etree.SubElement(root, "DetalleAprobacionComercial")
    etree.SubElement(detail, "Version").text = payload.version
    etree.SubElement(detail, "RNCEmisor").text = payload.rnc_emisor.strip()
    etree.SubElement(detail, "eNCF").text = payload.encf.strip()
    etree.SubElement(detail, "FechaEmision").text = payload.fecha_emision.strftime("%d-%m-%Y")
    etree.SubElement(detail, "MontoTotal").text = f"{Decimal(payload.monto_total):.2f}"
    etree.SubElement(detail, "RNCComprador").text = payload.rnc_comprador.strip()
    etree.SubElement(detail, "Estado").text = payload.estado
    if payload.estado == "2":
        etree.SubElement(detail, "DetalleMotivoRechazo").text = (
            payload.detalle_motivo_rechazo.strip()[:250]
        )
    etree.SubElement(detail, "FechaHoraAprobacionComercial").text = ts.strftime(
        "%d-%m-%Y %H:%M:%S"
    )

    return etree.tostring(root, encoding="utf-8", xml_declaration=True)
