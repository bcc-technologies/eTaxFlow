"""DGII Representación Impresa (RI) PDF generator with vector QR code.

Supports e-CF Tipo 31, 32 (including RFCE < RD$250,000), 33, and 34.
Builds a compact, deterministic, pure-vector PDF with embedded DGII
ConsultaTimbre / ConsultaTimbreFC QR code, 6-char CodigoSeguridad, and
FechaHoraFirma.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from django.core.exceptions import ValidationError

from documents.models import Document
from documents.services import store_generated_invoice_document
from ecf.dgii.xml_messages.ecf_types import RFCE_MAX_AMOUNT_DOP
from ecf.dgii.xml_preview.tipo_ecf_31_preview import invoice_uses_demo_or_unauthorized_encf
from ecf.printed.dgii_qr import build_dgii_qr_url, render_qr_pdf_commands
from invoicing.models import Invoice

RI_FILENAME_PREFIX = "ecf-ri-"
RI_INTERNAL_CODE_PREFIX = "ECFRI"

ECF_TYPE_TITLES: dict[str, str] = {
    "31": "Factura de Credito Fiscal Electronica (e-CF 31)",
    "32": "Factura de Consumo Electronica (e-CF 32)",
    "33": "Nota de Debito Electronica (e-CF 33)",
    "34": "Nota de Credito Electronica (e-CF 34)",
}


def _pdf_escape(value: str) -> bytes:
    safe = "".join(char if 32 <= ord(char) <= 255 else "?" for char in str(value))
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode(
        "latin-1", errors="replace"
    )


def _fmt_dec(value: Decimal | None) -> str:
    return f"{Decimal(value or 0):.2f}"


def _build_pdf_with_qr(text_lines: list[str], qr_commands: bytes) -> bytes:
    """Assemble a valid single/multi-page PDF containing text and vector QR on page 1."""
    page_size = 42
    page_chunks = [text_lines[i : i + page_size] for i in range(0, len(text_lines), page_size)] or [[]]

    object_specs: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    page_ids: list[int] = []
    next_id = 4

    for page_idx, lines in enumerate(page_chunks):
        text_cmds = [b"BT", b"/F1 10 Tf", b"45 795 Td"]
        for i, line in enumerate(lines):
            text_cmds.append(b"(" + _pdf_escape(line) + b") Tj")
            if i != len(lines) - 1:
                text_cmds.append(b"0 -15 Td")
        text_cmds.append(b"ET")
        stream = b"\n".join(text_cmds) + b"\n"
        if page_idx == 0:
            stream += qr_commands

        content_id = next_id
        page_id = next_id + 1
        next_id += 2
        object_specs[content_id] = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"endstream"
        )
        object_specs[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    object_specs[2] = f"<< /Type /Pages /Count {len(page_ids)} /Kids [{kids}] >>".encode("ascii")

    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for obj_id in sorted(object_specs):
        offsets[obj_id] = len(output)
        output.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        output.extend(object_specs[obj_id])
        output.extend(b"\nendobj\n")

    xref_offset = len(output)
    total_objects = max(object_specs) + 1
    output.extend(f"xref\n0 {total_objects}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for obj_id in range(1, total_objects):
        output.extend(f"{offsets[obj_id]:010d} 00000 n \n".encode("ascii"))
    output.extend(
        (
            f"trailer\n<< /Size {total_objects} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(output)


def build_dgii_ri_pdf(
    invoice: Invoice,
    *,
    security_code: str,
    signature_datetime: datetime,
    dgii_environment: str = "CERTIFICATION",
    allow_demo_encf: bool = False,
) -> tuple[bytes, str]:
    """Build DGII Printed Representation (RI) PDF bytes and its embedded QR URL.

    Returns ``(pdf_bytes, qr_url)``.
    """
    if invoice is None:
        raise ValidationError("Invoice must be provided.")
    ecf_type = str(getattr(invoice.fiscal_document_type_ref, "code", "") or "")
    if ecf_type not in ECF_TYPE_TITLES:
        raise ValidationError(
            f"Unsupported e-CF type {ecf_type!r} for RI PDF; expected one of {sorted(ECF_TYPE_TITLES)}."
        )
    if not invoice.official_encf:
        raise ValidationError("RI PDF requires official_encf.")
    if invoice_uses_demo_or_unauthorized_encf(invoice) and not allow_demo_encf:
        raise ValidationError("Demo/non-authorized eNCF requires allow_demo_encf=True.")

    sec = (security_code or "").strip()
    if len(sec) != 6:
        raise ValidationError("RI PDF requires a 6-character CodigoSeguridad.")

    is_rfce = ecf_type == "32" and Decimal(invoice.grand_total) < RFCE_MAX_AMOUNT_DOP
    issuer = invoice.issuer
    customer = invoice.customer

    qr_url = build_dgii_qr_url(
        rnc_emisor=getattr(issuer, "rnc", ""),
        rnc_comprador=getattr(customer, "rnc_or_id", None) if customer else None,
        encf=invoice.official_encf,
        fecha_emision=invoice.issue_date,
        monto_total=invoice.grand_total,
        fecha_firma=signature_datetime,
        codigo_seguridad=sec,
        is_rfce=is_rfce,
        environment=dgii_environment,
    )

    banner = (
        "PRODUCCION DGII"
        if dgii_environment.strip().upper() in {"PRODUCTION", "ECF"} and not allow_demo_encf
        else f"AMBIENTE NO PRODUCTIVO ({dgii_environment.strip().upper()})"
    )

    lines = [
        f"eTaxFlow — Representacion Impresa (RI) — {banner}",
        ECF_TYPE_TITLES[ecf_type],
        "",
        f"e-NCF: {invoice.official_encf}",
        f"Codigo interno: {invoice.internal_code}",
        f"Fecha emision: {invoice.issue_date.strftime('%d-%m-%Y')}",
        f"Vencimiento secuencia: {invoice.sequence_expiration_date.strftime('%d-%m-%Y') if invoice.sequence_expiration_date else 'N/A'}",
        f"Codigo de Seguridad: {sec}",
        f"Fecha de Firma Digital: {signature_datetime.strftime('%d-%m-%Y %H:%M:%S')}",
        "",
        f"Emisor: {getattr(issuer, 'legal_name', '')}",
        f"RNC Emisor: {getattr(issuer, 'rnc', '')}",
        f"Direccion Emisor: {getattr(issuer, 'address', '')}",
        f"Comprador: {getattr(customer, 'legal_name', '') if customer else 'Consumidor Final'}",
        f"RNC/ID Comprador: {getattr(customer, 'rnc_or_id', '') if customer else 'N/A'}",
        "",
        "DETALLE DE ITEMS",
    ]
    for line in invoice.lines.all().order_by("line_order", "id"):
        desc = (line.description or line.item_name_snapshot or "Item")[:65]
        lines.append(
            f"{line.line_order}. {desc} | Cant {line.quantity} | "
            f"Precio {_fmt_dec(line.unit_price)} | Total {_fmt_dec(line.line_total)}"
        )

    lines.extend(
        [
            "",
            f"Subtotal: {_fmt_dec(invoice.subtotal)} {invoice.currency}",
            f"ITBIS: {_fmt_dec(invoice.tax_total)} {invoice.currency}",
            f"Descuento: {_fmt_dec(invoice.discount_total)} {invoice.currency}",
            f"Monto Total: {_fmt_dec(invoice.grand_total)} {invoice.currency}",
            "",
            f"Verificacion DGII ({'ConsultaTimbreFC' if is_rfce else 'ConsultaTimbre'}): escanea el QR superior derecho.",
        ]
    )

    qr_commands = render_qr_pdf_commands(qr_url, origin_x=435.0, origin_y=675.0, size_pt=120.0)
    return _build_pdf_with_qr(lines, qr_commands), qr_url


def generate_dgii_ri_document(
    invoice: Invoice,
    *,
    security_code: str,
    signature_datetime: datetime,
    dgii_environment: str = "CERTIFICATION",
    created_by=None,
    allow_demo_encf: bool = False,
) -> tuple[Document, bool, str]:
    """Build, store, and audit a DGII Printed Representation (RI) PDF with QR."""
    pdf_bytes, qr_url = build_dgii_ri_pdf(
        invoice,
        security_code=security_code,
        signature_datetime=signature_datetime,
        dgii_environment=dgii_environment,
        allow_demo_encf=allow_demo_encf,
    )
    filename = f"{RI_FILENAME_PREFIX}{invoice.internal_code}.pdf"
    document, created = store_generated_invoice_document(
        invoice=invoice,
        payload_bytes=pdf_bytes,
        filename=filename,
        internal_code_prefix=RI_INTERNAL_CODE_PREFIX,
        document_kind="PDF",
        mime_type="application/pdf",
        audit_event_type="dgii_ri_pdf_generated",
        audit_message=f"DGII RI PDF with QR generated for invoice {invoice.internal_code}",
        audit_metadata_builder=lambda doc: {
            "document_id": doc.pk,
            "document_internal_code": doc.internal_code,
            "sha256": doc.sha256_hash,
            "file_size": doc.file_size,
            "dgii_environment": dgii_environment,
            "security_code": security_code,
            "qr_embedded": True,
        },
        created_by=created_by,
        match_original_filename=True,
    )
    return document, created, qr_url
