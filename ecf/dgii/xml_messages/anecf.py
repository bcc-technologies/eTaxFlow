"""ANECF (Anulación de Secuencias de e-NCF) v1.0 XML builder."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from lxml import etree

VALID_ANECF_TYPES = frozenset({"31", "32", "33", "34", "41", "43", "44", "45", "46", "47"})


@dataclass(frozen=True)
class ANECFSequenceRange:
    """Inclusive range of unused e-NCF sequences to cancel (e.g. E310000000001..E310000000005)."""

    encf_desde: str
    encf_hasta: str

    def count(self) -> int:
        desde = self.encf_desde.strip()
        hasta = self.encf_hasta.strip()
        if len(desde) != 13 or len(hasta) != 13:
            raise ValueError("ANECF e-NCF values must be 13 characters (e.g. E310000000001).")
        if desde[:3] != hasta[:3]:
            raise ValueError("ANECF range start and end must share the same 3-char prefix.")
        start_num = int(desde[3:])
        end_num = int(hasta[3:])
        if end_num < start_num:
            raise ValueError("ANECF encf_hasta must be >= encf_desde.")
        return (end_num - start_num) + 1


@dataclass(frozen=True)
class ANECFItem:
    tipo_ecf: str
    rangos: list[ANECFSequenceRange]


@dataclass(frozen=True)
class ANECFPayload:
    rnc_emisor: str
    items: list[ANECFItem]
    fecha_hora: datetime | None = None
    version: str = "1.0"


def build_anecf_xml(payload: ANECFPayload) -> bytes:
    """Build deterministic unsigned ANECF v1.0 XML ready for XMLDSig signing."""
    if not (payload.rnc_emisor or "").strip():
        raise ValueError("ANECF requires rnc_emisor.")
    if not payload.items:
        raise ValueError("ANECF requires at least one cancellation item.")

    line_counts: list[int] = []
    for item in payload.items:
        if item.tipo_ecf not in VALID_ANECF_TYPES:
            raise ValueError(f"Unsupported ANECF tipo_ecf={item.tipo_ecf!r}.")
        if not item.rangos:
            raise ValueError(f"ANECF item tipo_ecf={item.tipo_ecf} requires at least one range.")
        expected_prefix = f"E{item.tipo_ecf}"
        total_for_line = 0
        for rng in item.rangos:
            if not rng.encf_desde.strip().startswith(expected_prefix):
                raise ValueError(
                    f"Range {rng.encf_desde} does not match expected prefix {expected_prefix}."
                )
            total_for_line += rng.count()
        line_counts.append(total_for_line)

    grand_count = sum(line_counts)
    ts = payload.fecha_hora or datetime.now(timezone.utc)

    root = etree.Element("ANECF")
    encabezado = etree.SubElement(root, "Encabezado")
    etree.SubElement(encabezado, "Version").text = payload.version
    etree.SubElement(encabezado, "RncEmisor").text = payload.rnc_emisor.strip()
    etree.SubElement(encabezado, "CantidadeNCFAnulados").text = str(grand_count)
    etree.SubElement(encabezado, "FechaHoraAnulacioneNCF").text = ts.strftime("%d-%m-%Y %H:%M:%S")

    detalle = etree.SubElement(root, "DetalleAnulacion")
    for idx, (item, line_count) in enumerate(zip(payload.items, line_counts), start=1):
        anulacion = etree.SubElement(detalle, "Anulacion")
        etree.SubElement(anulacion, "NoLinea").text = str(idx)
        etree.SubElement(anulacion, "TipoeCF").text = item.tipo_ecf
        tabla = etree.SubElement(anulacion, "TablaRangoSecuenciasAnuladaseNCF")
        for rng in item.rangos:
            sec = etree.SubElement(tabla, "Secuencias")
            etree.SubElement(sec, "SecuenciaeNCFDesde").text = rng.encf_desde.strip()
            etree.SubElement(sec, "SecuenciaeNCFHasta").text = rng.encf_hasta.strip()
        etree.SubElement(anulacion, "CantidadeNCFAnulados").text = str(line_count)

    return etree.tostring(root, encoding="utf-8", xml_declaration=True)
