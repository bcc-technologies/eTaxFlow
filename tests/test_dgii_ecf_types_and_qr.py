"""Tests for DGII e-CF Tipo 32, RFCE, Tipo 33, Tipo 34, ANECF XML builders and QR RI PDFs."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from lxml import etree

from audit.models import AuditEvent
from contacts.models import Contact
from core.seed_demo import DEMO_ISSUER_RNC
from ecf.dgii.xml_messages import (
    ANECFItem,
    ANECFPayload,
    ANECFSequenceRange,
    ECFBuilderError,
    ECFReferenceInfo,
    build_anecf_xml,
    build_rfce_xml,
    build_tipo32_xml,
    build_tipo33_xml,
    build_tipo34_xml,
)
from ecf.printed.dgii_qr import build_dgii_qr_url, render_qr_pdf_commands
from ecf.printed.ri_pdf import build_dgii_ri_pdf, generate_dgii_ri_document
from ecf.signing import EphemeralTestSignerBackend, extract_security_code, verify_xml_enveloped
from fiscal.models import (
    BillingIndicator,
    FiscalDocumentType,
    FiscalIncomeType,
    PaymentType,
)
from invoicing.models import Invoice, InvoiceLine
from organizations.models import Organization


class DGIIECFTypesAndQRTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="ecf-builder", password="pw")
        self.issuer = Organization.objects.create(
            legal_name="BARREIRO CASANOVA CASTILLO TECHNOLOGIES, S.R.L.",
            commercial_name="BCC Technologies",
            rnc=DEMO_ISSUER_RNC,
            address="Santo Domingo, RD",
            email="facturacion@bcctechnologies.com.do",
        )
        self.customer = Contact.objects.create(
            contact_type="CLIENT",
            legal_name="Cliente Empresarial S.R.L.",
            commercial_name="Cliente Empresarial",
            rnc_or_id="131000088",
            address="Av. Winston Churchill",
            email="pagos@cliente.example",
        )
        self.income_type = FiscalIncomeType.objects.create(code="01", name="Ingresos por operaciones")
        self.payment_type = PaymentType.objects.create(code="1", name="Contado")
        self.billing_itbis18 = BillingIndicator.objects.create(code="1", name="Facturado ITBIS 18%")
        self.billing_exempt = BillingIndicator.objects.create(code="4", name="Exento")

        self.types = {}
        for code, name, group in (
            ("31", "Credito Fiscal", "INVOICE"),
            ("32", "Consumo", "CONSUMER_INVOICE"),
            ("33", "Nota de Debito", "DEBIT_NOTE"),
            ("34", "Nota de Credito", "CREDIT_NOTE"),
        ):
            self.types[code] = FiscalDocumentType.objects.create(
                code=code,
                name=name,
                document_group=group,
                direction="OUTBOUND",
            )
        self.signer = EphemeralTestSignerBackend()
        self.sig_dt = datetime(2026, 12, 21, 17, 30, 0, tzinfo=timezone.utc)

    def _create_invoice(
        self,
        *,
        code: str,
        ecf_type: str,
        encf: str,
        unit_price: Decimal = Decimal("1000.00"),
        tax_rate: Decimal = Decimal("18.00"),
        billing_indicator: BillingIndicator | None = None,
        issue_date: date = date(2026, 12, 21),
        sequence_expiration_date: date | None = date(2027, 12, 31),
    ) -> Invoice:
        inv = Invoice.objects.create(
            issuer=self.issuer,
            customer=self.customer,
            invoice_direction="OUTBOUND",
            lifecycle_status="APPROVED",
            currency="DOP",
            issue_date=issue_date,
            sequence_expiration_date=sequence_expiration_date,
            fiscal_document_type_ref=self.types[ecf_type],
            income_type=self.income_type,
            payment_type=self.payment_type,
            official_encf=encf,
            created_by=self.user,
            internal_code=code,
        )
        InvoiceLine.objects.create(
            invoice=inv,
            line_order=1,
            description="Servicio de Consultoria",
            item_name_snapshot="Consultoria TI",
            unit_snapshot="SERVICE",
            tax_rate_snapshot="ITBIS_18",
            currency_snapshot="DOP",
            billing_indicator=billing_indicator or self.billing_itbis18,
            quantity=Decimal("1.00"),
            unit_price=unit_price,
            tax_rate=tax_rate,
        )
        inv.refresh_from_db()
        return inv

    def test_tipo32_and_rfce_xml_build_sign_and_verify(self):
        inv = self._create_invoice(
            code="BCC-FC-2026-000001",
            ecf_type="32",
            encf="E320000000001",
            unit_price=Decimal("1000.00"),
            sequence_expiration_date=None,
        )
        xml_bytes = build_tipo32_xml(inv, signature_datetime=self.sig_dt, allow_demo_encf=True)
        root = etree.fromstring(xml_bytes)
        self.assertEqual(root.tag, "ECF")
        self.assertEqual(root.findtext("Encabezado/IdDoc/TipoeCF"), "32")
        self.assertIsNone(root.find("Encabezado/IdDoc/FechaVencimientoSecuencia"))
        self.assertEqual(root.findtext("Encabezado/Totales/MontoTotal"), "1180.00")

        signed_32 = self.signer.sign_xml(xml_bytes)
        valid, _, reason = verify_xml_enveloped(signed_32.signed_xml_bytes)
        self.assertTrue(valid, reason)
        sec_code = extract_security_code(signed_32.signed_xml_bytes)

        # Build RFCE (< RD$250,000) using the 6-char security code from the signed Tipo 32.
        rfce_bytes = build_rfce_xml(inv, codigo_seguridad_ecf=sec_code, allow_demo_encf=True)
        rfce_root = etree.fromstring(rfce_bytes)
        self.assertEqual(rfce_root.tag, "RFCE")
        self.assertEqual(rfce_root.findtext("Encabezado/CodigoSeguridadeCF"), sec_code)
        signed_rfce = self.signer.sign_xml(rfce_bytes)
        rfce_valid, _, _ = verify_xml_enveloped(signed_rfce.signed_xml_bytes)
        self.assertTrue(rfce_valid)

        # RFCE must reject Tipo 32 invoices >= RD$250,000.
        big_inv = self._create_invoice(
            code="BCC-FC-2026-000002",
            ecf_type="32",
            encf="E320000000002",
            unit_price=Decimal("260000.00"),
            tax_rate=Decimal("0.00"),
            billing_indicator=self.billing_exempt,
        )
        with self.assertRaises(ECFBuilderError):
            build_rfce_xml(big_inv, codigo_seguridad_ecf=sec_code, allow_demo_encf=True)

    def test_tipo33_nota_debito_includes_reference_and_signs(self):
        inv = self._create_invoice(
            code="BCC-ND-2026-000001",
            ecf_type="33",
            encf="E330000000001",
            unit_price=Decimal("250.00"),
        )
        ref = ECFReferenceInfo(
            ncf_modificado="E310000000001",
            fecha_ncf_modificado=date(2026, 12, 10),
            codigo_modificacion="3",
            razon_modificacion="Ajuste de monto por horas adicionales",
        )
        xml_bytes = build_tipo33_xml(inv, reference=ref, signature_datetime=self.sig_dt, allow_demo_encf=True)
        root = etree.fromstring(xml_bytes)
        self.assertEqual(root.findtext("Encabezado/IdDoc/TipoeCF"), "33")
        self.assertEqual(root.findtext("InformacionReferencia/NCFModificado"), "E310000000001")
        self.assertEqual(root.findtext("InformacionReferencia/CodigoModificacion"), "3")

        signed = self.signer.sign_xml(xml_bytes)
        valid, _, _ = verify_xml_enveloped(signed.signed_xml_bytes)
        self.assertTrue(valid)

    def test_tipo34_nota_credito_auto_computes_indicador_30_days(self):
        # Within 30 days -> IndicadorNotaCredito = "0"
        inv_recent = self._create_invoice(
            code="BCC-NC-2026-000001",
            ecf_type="34",
            encf="E340000000001",
            issue_date=date(2026, 12, 21),
            sequence_expiration_date=None,
        )
        ref_recent = ECFReferenceInfo(
            ncf_modificado="E310000000001",
            fecha_ncf_modificado=date(2026, 12, 1),
            codigo_modificacion="1",
            razon_modificacion="Anulacion total",
        )
        xml_recent = build_tipo34_xml(inv_recent, reference=ref_recent, signature_datetime=self.sig_dt, allow_demo_encf=True)
        root_recent = etree.fromstring(xml_recent)
        self.assertEqual(root_recent.findtext("Encabezado/IdDoc/IndicadorNotaCredito"), "0")
        self.assertIsNone(root_recent.find("Encabezado/IdDoc/FechaVencimientoSecuencia"))

        # Older than 30 days -> IndicadorNotaCredito = "1"
        ref_old = ECFReferenceInfo(
            ncf_modificado="E310000000001",
            fecha_ncf_modificado=date(2026, 10, 1),
            codigo_modificacion="3",
            razon_modificacion="Descuento posterior a 30 dias",
        )
        xml_old = build_tipo34_xml(inv_recent, reference=ref_old, signature_datetime=self.sig_dt, allow_demo_encf=True)
        root_old = etree.fromstring(xml_old)
        self.assertEqual(root_old.findtext("Encabezado/IdDoc/IndicadorNotaCredito"), "1")

        signed = self.signer.sign_xml(xml_old)
        valid, _, _ = verify_xml_enveloped(signed.signed_xml_bytes)
        self.assertTrue(valid)

    def test_anecf_sequence_cancellation_counts_and_signs(self):
        payload = ANECFPayload(
            rnc_emisor=DEMO_ISSUER_RNC,
            items=[
                ANECFItem(
                    tipo_ecf="31",
                    rangos=[
                        ANECFSequenceRange("E310000000010", "E310000000014"),  # 5
                        ANECFSequenceRange("E310000000020", "E310000000020"),  # 1
                    ],
                ),
                ANECFItem(
                    tipo_ecf="32",
                    rangos=[ANECFSequenceRange("E320000000001", "E320000000003")],  # 3
                ),
            ],
            fecha_hora=self.sig_dt,
        )
        xml_bytes = build_anecf_xml(payload)
        root = etree.fromstring(xml_bytes)
        self.assertEqual(root.tag, "ANECF")
        self.assertEqual(root.findtext("Encabezado/CantidadeNCFAnulados"), "9")
        anulaciones = root.findall("DetalleAnulacion/Anulacion")
        self.assertEqual(len(anulaciones), 2)
        self.assertEqual(anulaciones[0].findtext("CantidadeNCFAnulados"), "6")
        self.assertEqual(anulaciones[1].findtext("CantidadeNCFAnulados"), "3")

        signed = self.signer.sign_xml(xml_bytes)
        valid, _, _ = verify_xml_enveloped(signed.signed_xml_bytes)
        self.assertTrue(valid)

        # Prefix mismatch rejected.
        with self.assertRaises(ValueError):
            build_anecf_xml(
                ANECFPayload(
                    rnc_emisor=DEMO_ISSUER_RNC,
                    items=[ANECFItem("31", [ANECFSequenceRange("E320000000001", "E320000000002")])],
                )
            )

    def test_dgii_qr_urls_and_vector_ri_pdf_generation(self):
        # Standard ConsultaTimbre URL (Tipo 31)
        url_std = build_dgii_qr_url(
            rnc_emisor=DEMO_ISSUER_RNC,
            rnc_comprador="131000088",
            encf="E310000000001",
            fecha_emision=date(2026, 12, 21),
            monto_total=Decimal("1180.00"),
            fecha_firma=self.sig_dt,
            codigo_seguridad="Ab12Cd",
            environment="CERTIFICATION",
        )
        self.assertTrue(url_std.startswith("https://ecf.dgii.gov.do/certecf/ConsultaTimbre?"))
        self.assertIn("CodigoSeguridad=Ab12Cd", url_std)
        self.assertIn("FechaEmision=21-12-2026", url_std)

        # RFCE ConsultaTimbreFC URL (Tipo 32 < RD$250,000)
        url_fc = build_dgii_qr_url(
            rnc_emisor=DEMO_ISSUER_RNC,
            encf="E320000000001",
            monto_total=Decimal("1180.00"),
            codigo_seguridad="Xy98Zw",
            is_rfce=True,
            environment="PRODUCTION",
        )
        self.assertTrue(url_fc.startswith("https://ecf.dgii.gov.do/ecf/ConsultaTimbreFC?"))
        self.assertIn("CodigoSeguridad=Xy98Zw", url_fc)
        self.assertNotIn("FechaFirma=", url_fc)

        # Vector QR commands emit PDF rectangle fills
        cmds = render_qr_pdf_commands(url_std)
        self.assertIn(b" re f", cmds)

        # Full RI PDF + Document vault persistence with idempotency
        inv = self._create_invoice(
            code="BCC-RI-2026-000001",
            ecf_type="32",
            encf="E320000000010",
            unit_price=Decimal("1000.00"),
            sequence_expiration_date=None,
        )
        pdf_bytes, qr_url = build_dgii_ri_pdf(
            inv,
            security_code="Ab12Cd",
            signature_datetime=self.sig_dt,
            dgii_environment="CERTIFICATION",
            allow_demo_encf=True,
        )
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
        self.assertIn(b" re f", pdf_bytes)
        self.assertIn(b"Codigo de Seguridad: Ab12Cd", pdf_bytes)
        self.assertIn("ConsultaTimbreFC", qr_url)

        doc1, created1, _ = generate_dgii_ri_document(
            inv,
            security_code="Ab12Cd",
            signature_datetime=self.sig_dt,
            dgii_environment="CERTIFICATION",
            created_by=self.user,
            allow_demo_encf=True,
        )
        doc2, created2, _ = generate_dgii_ri_document(
            inv,
            security_code="Ab12Cd",
            signature_datetime=self.sig_dt,
            dgii_environment="CERTIFICATION",
            created_by=self.user,
            allow_demo_encf=True,
        )
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(doc1.pk, doc2.pk)
        self.assertTrue(
            AuditEvent.objects.filter(event_type="dgii_ri_pdf_generated", entity_id=inv.pk).exists()
        )
