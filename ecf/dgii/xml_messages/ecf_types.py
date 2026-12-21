"""DGII e-CF XML builders for Tipo 31, Tipo 32, RFCE, Tipo 33, and Tipo 34.

Follows Formato e-CF v1.0 element ordering, DD-MM-YYYY date formatting,
2-decimal totals (up to 4 decimals for PrecioUnitarioItem), and omits empty
tags per DGII validation rules. Output is unsigned UTF-8 XML ready for
XMLDSig signing via ``ecf.signing``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from lxml import etree

from ecf.dgii.xml_preview.tipo_ecf_31_preview import invoice_uses_demo_or_unauthorized_encf
from invoicing.models import Invoice

RFCE_MAX_AMOUNT_DOP = Decimal("250000.00")
VALID_MODIFICATION_CODES = frozenset({"1", "2", "3", "4", "5"})


class ECFBuilderError(ValidationError):
    """Raised when an invoice lacks required data for the requested e-CF XML type."""


@dataclass(frozen=True)
class ECFReferenceInfo:
    """InformacionReferencia required by Tipo 33 (Nota de Débito) and Tipo 34 (Nota de Crédito)."""

    ncf_modificado: str
    fecha_ncf_modificado: date
    codigo_modificacion: str  # "1".."5"
    rnc_otro_contribuyente: str | None = None
    razon_modificacion: str = ""


def _fmt_date(value: date) -> str:
    return value.strftime("%d-%m-%Y")


def _fmt_datetime(value: datetime) -> str:
    return value.strftime("%d-%m-%Y %H:%M:%S")


def _fmt_dec(value: Decimal, places: int = 2) -> str:
    return f"{Decimal(value):.{places}f}"


def _fmt_unit_price(value: Decimal) -> str:
    quantized = Decimal(value).quantize(Decimal("0.0001"))
    text = f"{quantized:.4f}".rstrip("0").rstrip(".")
    if "." not in text:
        return f"{text}.00"
    if len(text.split(".")[1]) == 1:
        return f"{text}0"
    return text


def _sub(parent: etree._Element, tag: str, value: object) -> etree._Element:
    el = etree.SubElement(parent, tag)
    el.text = str(value)
    return el


def _trunc(value: str | None, max_len: int) -> str:
    text = (value or "").strip()
    return text[:max_len]


def _indicador_bien_o_servicio(line) -> str:
    product = getattr(line, "product_service", None)
    if product is not None and getattr(product, "item_type", None) == "PRODUCT":
        return "1"
    return "2"


def _resolve_signature_datetime(invoice: Invoice, signature_datetime: datetime | None) -> datetime:
    if signature_datetime is not None:
        return signature_datetime
    try:
        ecf_doc = invoice.ecf_document
    except ObjectDoesNotExist:
        ecf_doc = None
    if ecf_doc is not None and ecf_doc.signature_datetime is not None:
        return ecf_doc.signature_datetime
    return datetime.now(timezone.utc)


def _validate_common_invoice(
    invoice: Invoice,
    *,
    expected_tipoe_cf: str,
    allow_demo_encf: bool,
    require_sequence_expiration: bool,
    require_customer_rnc: bool,
) -> list:
    errors: list[str] = []
    if invoice is None:
        raise ECFBuilderError("Invoice must be provided.")
    fiscal_ref = getattr(invoice, "fiscal_document_type_ref", None)
    if fiscal_ref is None or str(fiscal_ref.code) != expected_tipoe_cf:
        actual = getattr(fiscal_ref, "code", None)
        errors.append(
            f"Expected fiscal_document_type_ref.code == {expected_tipoe_cf!r} (got {actual!r})."
        )
    if not invoice.issuer_id:
        errors.append("Invoice must have an issuer.")
    if not invoice.official_encf:
        errors.append("Invoice must have official_encf.")
    elif invoice_uses_demo_or_unauthorized_encf(invoice) and not allow_demo_encf:
        errors.append("Demo/non-authorized eNCF requires allow_demo_encf=True.")
    if require_sequence_expiration and not invoice.sequence_expiration_date:
        errors.append(f"Tipo {expected_tipoe_cf} requires sequence_expiration_date.")
    if not invoice.income_type_id:
        errors.append("Invoice must have income_type.")
    if not invoice.payment_type_id:
        errors.append("Invoice must have payment_type.")
    if invoice.grand_total is None or invoice.grand_total <= Decimal("0.00"):
        errors.append("Invoice must have a positive grand_total.")
    if require_customer_rnc:
        if not invoice.customer_id or not (getattr(invoice.customer, "rnc_or_id", "") or "").strip():
            errors.append(f"Tipo {expected_tipoe_cf} requires customer with rnc_or_id.")
    lines = list(invoice.lines.all().order_by("line_order", "id"))
    if not lines:
        errors.append("Invoice must have at least one line.")
    for line in lines:
        if not line.billing_indicator_id:
            errors.append(f"Invoice line {line.pk} is missing billing_indicator.")
        if not (line.item_name_snapshot or line.description):
            errors.append(f"Invoice line {line.pk} is missing item name/description.")
    if errors:
        raise ECFBuilderError(errors)
    return lines


def _validate_reference(reference: ECFReferenceInfo | None) -> None:
    if reference is None:
        raise ECFBuilderError("InformacionReferencia is required.")
    errors: list[str] = []
    if not (reference.ncf_modificado or "").strip():
        errors.append("reference.ncf_modificado is required.")
    if reference.fecha_ncf_modificado is None:
        errors.append("reference.fecha_ncf_modificado is required.")
    if reference.codigo_modificacion not in VALID_MODIFICATION_CODES:
        errors.append(
            f"reference.codigo_modificacion must be one of {sorted(VALID_MODIFICATION_CODES)}."
        )
    if errors:
        raise ECFBuilderError(errors)


def _append_emisor(encabezado: etree._Element, invoice: Invoice) -> None:
    issuer = invoice.issuer
    emisor = etree.SubElement(encabezado, "Emisor")
    _sub(emisor, "RNCEmisor", (issuer.rnc or "").strip())
    _sub(emisor, "RazonSocialEmisor", _trunc(issuer.legal_name, 150))
    if (issuer.commercial_name or "").strip():
        _sub(emisor, "NombreComercial", _trunc(issuer.commercial_name, 150))
    if (issuer.address or "").strip():
        _sub(emisor, "DireccionEmisor", _trunc(issuer.address, 100))
    if (issuer.email or "").strip():
        _sub(emisor, "CorreoEmisor", _trunc(issuer.email, 80))
    if invoice.internal_code and len(invoice.internal_code) <= 20:
        _sub(emisor, "NumeroFacturaInterna", invoice.internal_code)
    _sub(emisor, "FechaEmision", _fmt_date(invoice.issue_date))


def _append_comprador(
    encabezado: etree._Element,
    invoice: Invoice,
    *,
    required: bool,
) -> None:
    customer = invoice.customer
    if customer is None:
        if required:
            raise ECFBuilderError("Customer is required for this e-CF type.")
        return
    rnc = (customer.rnc_or_id or "").strip()
    legal_name = _trunc(customer.legal_name, 150)
    if not required and not rnc and not legal_name:
        return
    comprador = etree.SubElement(encabezado, "Comprador")
    if rnc:
        _sub(comprador, "RNCComprador", rnc)
    if legal_name:
        _sub(comprador, "RazonSocialComprador", legal_name)
    if (customer.email or "").strip():
        _sub(comprador, "CorreoComprador", _trunc(customer.email, 80))
    if (customer.address or "").strip():
        _sub(comprador, "DireccionComprador", _trunc(customer.address, 100))


def _append_totales(encabezado: etree._Element, invoice: Invoice, lines: list) -> None:
    totales = etree.SubElement(encabezado, "Totales")
    zero = Decimal("0.00")
    gravado_i1 = zero
    gravado_i2 = zero
    gravado_i3 = zero
    exento = zero
    itbis_18 = zero
    itbis_16 = zero

    for line in lines:
        net = (line.quantity * line.unit_price) - line.discount_amount
        ind = line.billing_indicator.code if line.billing_indicator_id else "1"
        if ind == "1":
            gravado_i1 += net
            itbis_18 += line.tax_amount
        elif ind == "2":
            gravado_i2 += net
            itbis_16 += line.tax_amount
        elif ind == "3":
            gravado_i3 += net
        elif ind == "4":
            exento += net
        else:
            gravado_i1 += net
            itbis_18 += line.tax_amount

    gravado_total = gravado_i1 + gravado_i2 + gravado_i3
    if gravado_total > zero:
        _sub(totales, "MontoGravadoTotal", _fmt_dec(gravado_total))
    if gravado_i1 > zero:
        _sub(totales, "MontoGravadoI1", _fmt_dec(gravado_i1))
    if gravado_i2 > zero:
        _sub(totales, "MontoGravadoI2", _fmt_dec(gravado_i2))
    if gravado_i3 > zero:
        _sub(totales, "MontoGravadoI3", _fmt_dec(gravado_i3))
    if exento > zero:
        _sub(totales, "MontoExento", _fmt_dec(exento))
    if gravado_i1 > zero:
        _sub(totales, "ITBIS1", "18")
    if gravado_i2 > zero:
        _sub(totales, "ITBIS2", "16")
    if gravado_i3 > zero:
        _sub(totales, "ITBIS3", "0")
    total_itbis = itbis_18 + itbis_16
    if total_itbis > zero:
        _sub(totales, "TotalITBIS", _fmt_dec(total_itbis))
    if itbis_18 > zero:
        _sub(totales, "TotalITBIS1", _fmt_dec(itbis_18))
    if itbis_16 > zero:
        _sub(totales, "TotalITBIS2", _fmt_dec(itbis_16))
    _sub(totales, "MontoTotal", _fmt_dec(invoice.grand_total))
    _sub(totales, "ValorPagar", _fmt_dec(invoice.grand_total))


def _append_detalles(root: etree._Element, lines: list) -> None:
    detalles = etree.SubElement(root, "DetallesItems")
    for line in lines:
        item = etree.SubElement(detalles, "Item")
        _sub(item, "NumeroLinea", line.line_order)
        _sub(item, "IndicadorFacturacion", line.billing_indicator.code)
        _sub(item, "NombreItem", _trunc(line.item_name_snapshot or line.description, 80))
        _sub(item, "IndicadorBienoServicio", _indicador_bien_o_servicio(line))
        if (line.description or "").strip():
            _sub(item, "DescripcionItem", _trunc(line.description, 1000))
        _sub(item, "CantidadItem", _fmt_dec(line.quantity))
        _sub(item, "PrecioUnitarioItem", _fmt_unit_price(line.unit_price))
        if line.discount_amount and line.discount_amount > Decimal("0.00"):
            _sub(item, "DescuentoMonto", _fmt_dec(line.discount_amount))
        _sub(item, "MontoItem", _fmt_dec(line.line_total))


def _append_reference(root: etree._Element, reference: ECFReferenceInfo) -> None:
    ref_el = etree.SubElement(root, "InformacionReferencia")
    _sub(ref_el, "NCFModificado", reference.ncf_modificado.strip())
    if (reference.rnc_otro_contribuyente or "").strip():
        _sub(ref_el, "RNCOtroContribuyente", reference.rnc_otro_contribuyente.strip())
    _sub(ref_el, "FechaNCFModificado", _fmt_date(reference.fecha_ncf_modificado))
    _sub(ref_el, "CodigoModificacion", reference.codigo_modificacion)
    if (reference.razon_modificacion or "").strip():
        _sub(ref_el, "RazonModificacion", _trunc(reference.razon_modificacion, 90))


def build_tipo31_xml(
    invoice: Invoice,
    *,
    signature_datetime: datetime | None = None,
    allow_demo_encf: bool = False,
) -> bytes:
    """Build unsigned Tipo 31 (Factura de Crédito Fiscal Electrónica) XML."""
    lines = _validate_common_invoice(
        invoice,
        expected_tipoe_cf="31",
        allow_demo_encf=allow_demo_encf,
        require_sequence_expiration=True,
        require_customer_rnc=True,
    )

    root = etree.Element("ECF")
    encabezado = etree.SubElement(root, "Encabezado")
    _sub(encabezado, "Version", "1.0")

    id_doc = etree.SubElement(encabezado, "IdDoc")
    _sub(id_doc, "TipoeCF", "31")
    _sub(id_doc, "eNCF", invoice.official_encf)
    _sub(id_doc, "FechaVencimientoSecuencia", _fmt_date(invoice.sequence_expiration_date))
    _sub(id_doc, "TipoIngresos", invoice.income_type.code)
    _sub(id_doc, "TipoPago", invoice.payment_type.code)
    if invoice.due_date is not None:
        _sub(id_doc, "FechaLimitePago", _fmt_date(invoice.due_date))

    _append_emisor(encabezado, invoice)
    _append_comprador(encabezado, invoice, required=True)
    _append_totales(encabezado, invoice, lines)
    _append_detalles(root, lines)
    _sub(root, "FechaHoraFirma", _fmt_datetime(_resolve_signature_datetime(invoice, signature_datetime)))
    return etree.tostring(root, encoding="utf-8", xml_declaration=True)


def build_tipo32_xml(
    invoice: Invoice,
    *,
    signature_datetime: datetime | None = None,
    allow_demo_encf: bool = False,
) -> bytes:
    """Build unsigned Tipo 32 (Factura de Consumo Electrónica) XML."""
    require_rnc = bool(
        invoice is not None
        and invoice.grand_total is not None
        and invoice.grand_total >= RFCE_MAX_AMOUNT_DOP
    )
    lines = _validate_common_invoice(
        invoice,
        expected_tipoe_cf="32",
        allow_demo_encf=allow_demo_encf,
        require_sequence_expiration=False,
        require_customer_rnc=require_rnc,
    )

    root = etree.Element("ECF")
    encabezado = etree.SubElement(root, "Encabezado")
    _sub(encabezado, "Version", "1.0")

    id_doc = etree.SubElement(encabezado, "IdDoc")
    _sub(id_doc, "TipoeCF", "32")
    _sub(id_doc, "eNCF", invoice.official_encf)
    _sub(id_doc, "TipoIngresos", invoice.income_type.code)
    _sub(id_doc, "TipoPago", invoice.payment_type.code)
    if invoice.due_date is not None:
        _sub(id_doc, "FechaLimitePago", _fmt_date(invoice.due_date))

    _append_emisor(encabezado, invoice)
    _append_comprador(encabezado, invoice, required=require_rnc)
    _append_totales(encabezado, invoice, lines)
    _append_detalles(root, lines)
    _sub(root, "FechaHoraFirma", _fmt_datetime(_resolve_signature_datetime(invoice, signature_datetime)))
    return etree.tostring(root, encoding="utf-8", xml_declaration=True)


def build_rfce_xml(
    invoice: Invoice,
    *,
    codigo_seguridad_ecf: str,
    allow_demo_encf: bool = False,
) -> bytes:
    """Build unsigned RFCE (Resumen Factura de Consumo Electrónica < RD$250,000) XML."""
    lines = _validate_common_invoice(
        invoice,
        expected_tipoe_cf="32",
        allow_demo_encf=allow_demo_encf,
        require_sequence_expiration=False,
        require_customer_rnc=False,
    )
    if invoice.grand_total >= RFCE_MAX_AMOUNT_DOP:
        raise ECFBuilderError(
            f"RFCE applies only to Tipo 32 invoices below {RFCE_MAX_AMOUNT_DOP} DOP."
        )
    sec_code = (codigo_seguridad_ecf or "").strip()
    if len(sec_code) != 6:
        raise ECFBuilderError(
            "RFCE requires the 6-character CodigoSeguridadeCF from the signed Tipo 32 e-CF."
        )

    root = etree.Element("RFCE")
    encabezado = etree.SubElement(root, "Encabezado")
    _sub(encabezado, "Version", "1.0")

    id_doc = etree.SubElement(encabezado, "IdDoc")
    _sub(id_doc, "TipoeCF", "32")
    _sub(id_doc, "eNCF", invoice.official_encf)
    _sub(id_doc, "TipoIngresos", invoice.income_type.code)
    _sub(id_doc, "TipoPago", invoice.payment_type.code)

    _append_emisor(encabezado, invoice)
    _append_comprador(encabezado, invoice, required=False)
    _append_totales(encabezado, invoice, lines)
    _sub(encabezado, "CodigoSeguridadeCF", sec_code)
    return etree.tostring(root, encoding="utf-8", xml_declaration=True)


def build_tipo33_xml(
    invoice: Invoice,
    *,
    reference: ECFReferenceInfo,
    signature_datetime: datetime | None = None,
    allow_demo_encf: bool = False,
) -> bytes:
    """Build unsigned Tipo 33 (Nota de Débito Electrónica) XML."""
    _validate_reference(reference)
    lines = _validate_common_invoice(
        invoice,
        expected_tipoe_cf="33",
        allow_demo_encf=allow_demo_encf,
        require_sequence_expiration=True,
        require_customer_rnc=True,
    )

    root = etree.Element("ECF")
    encabezado = etree.SubElement(root, "Encabezado")
    _sub(encabezado, "Version", "1.0")

    id_doc = etree.SubElement(encabezado, "IdDoc")
    _sub(id_doc, "TipoeCF", "33")
    _sub(id_doc, "eNCF", invoice.official_encf)
    _sub(id_doc, "FechaVencimientoSecuencia", _fmt_date(invoice.sequence_expiration_date))
    _sub(id_doc, "TipoIngresos", invoice.income_type.code)
    _sub(id_doc, "TipoPago", invoice.payment_type.code)
    if invoice.due_date is not None:
        _sub(id_doc, "FechaLimitePago", _fmt_date(invoice.due_date))

    _append_emisor(encabezado, invoice)
    _append_comprador(encabezado, invoice, required=True)
    _append_totales(encabezado, invoice, lines)
    _append_detalles(root, lines)
    _append_reference(root, reference)
    _sub(root, "FechaHoraFirma", _fmt_datetime(_resolve_signature_datetime(invoice, signature_datetime)))
    return etree.tostring(root, encoding="utf-8", xml_declaration=True)


def build_tipo34_xml(
    invoice: Invoice,
    *,
    reference: ECFReferenceInfo,
    indicador_nota_credito: str | None = None,
    signature_datetime: datetime | None = None,
    allow_demo_encf: bool = False,
) -> bytes:
    """Build unsigned Tipo 34 (Nota de Crédito Electrónica) XML.

    Automatically computes ``IndicadorNotaCredito`` (``0`` if issued within 30
    days of ``reference.fecha_ncf_modificado``, ``1`` if > 30 days) unless
    explicitly overridden.
    """
    _validate_reference(reference)
    lines = _validate_common_invoice(
        invoice,
        expected_tipoe_cf="34",
        allow_demo_encf=allow_demo_encf,
        require_sequence_expiration=False,
        require_customer_rnc=True,
    )

    if indicador_nota_credito is None:
        delta_days = (invoice.issue_date - reference.fecha_ncf_modificado).days
        ind_nc = "1" if delta_days > 30 else "0"
    else:
        if indicador_nota_credito not in {"0", "1"}:
            raise ECFBuilderError("indicador_nota_credito must be '0' or '1'.")
        ind_nc = indicador_nota_credito

    root = etree.Element("ECF")
    encabezado = etree.SubElement(root, "Encabezado")
    _sub(encabezado, "Version", "1.0")

    id_doc = etree.SubElement(encabezado, "IdDoc")
    _sub(id_doc, "TipoeCF", "34")
    _sub(id_doc, "eNCF", invoice.official_encf)
    _sub(id_doc, "IndicadorNotaCredito", ind_nc)
    _sub(id_doc, "TipoIngresos", invoice.income_type.code)
    _sub(id_doc, "TipoPago", invoice.payment_type.code)

    _append_emisor(encabezado, invoice)
    _append_comprador(encabezado, invoice, required=True)
    _append_totales(encabezado, invoice, lines)
    _append_detalles(root, lines)
    _append_reference(root, reference)
    _sub(root, "FechaHoraFirma", _fmt_datetime(_resolve_signature_datetime(invoice, signature_datetime)))
    return etree.tostring(root, encoding="utf-8", xml_declaration=True)
