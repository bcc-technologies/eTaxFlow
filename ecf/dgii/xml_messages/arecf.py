"""ARECF (Acuse de Recibo de e-CF) v1.0 XML builder."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from lxml import etree

VALID_ARECF_STATES = frozenset({"0", "1"})  # 0 = e-CF recibido, 1 = e-CF no recibido
VALID_REJECTION_CODES = frozenset({"1", "2", "3", "4"})


@dataclass(frozen=True)
class ARECFPayload:
    rnc_emisor: str
    rnc_comprador: str
    encf: str
    estado: str  # "0" recibido | "1" no recibido
    codigo_motivo_no_recibido: str | None = None
    fecha_hora: datetime | None = None
    version: str = "1.0"


def build_arecf_xml(payload: ARECFPayload) -> bytes:
    """Build deterministic unsigned ARECF v1.0 XML ready for XMLDSig signing."""
    if not payload.rnc_emisor or not payload.rnc_emisor.strip():
        raise ValueError("ARECF requires rnc_emisor.")
    if not payload.rnc_comprador or not payload.rnc_comprador.strip():
        raise ValueError("ARECF requires rnc_comprador.")
    if not payload.encf or not payload.encf.strip():
        raise ValueError("ARECF requires encf.")
    if payload.estado not in VALID_ARECF_STATES:
        raise ValueError("ARECF estado must be '0' (recibido) or '1' (no recibido).")
    if payload.estado == "1":
        if payload.codigo_motivo_no_recibido not in VALID_REJECTION_CODES:
            raise ValueError(
                "ARECF estado='1' requires codigo_motivo_no_recibido in {'1','2','3','4'}."
            )

    ts = payload.fecha_hora or datetime.now(timezone.utc)
    root = etree.Element("ARECF")
    detail = etree.SubElement(root, "DetalleAcusedeRecibo")
    etree.SubElement(detail, "Version").text = payload.version
    etree.SubElement(detail, "RNCEmisor").text = payload.rnc_emisor.strip()
    etree.SubElement(detail, "RNCComprador").text = payload.rnc_comprador.strip()
    etree.SubElement(detail, "eNCF").text = payload.encf.strip()
    etree.SubElement(detail, "Estado").text = payload.estado
    if payload.estado == "1" and payload.codigo_motivo_no_recibido:
        etree.SubElement(detail, "CodigoMotivoNoRecibido").text = payload.codigo_motivo_no_recibido
    etree.SubElement(detail, "FechaHoraAcuseRecibo").text = ts.strftime("%d-%m-%Y %H:%M:%S")

    return etree.tostring(root, encoding="utf-8", xml_declaration=True)
