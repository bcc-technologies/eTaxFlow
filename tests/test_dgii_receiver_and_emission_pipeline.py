"""Offline integration tests for DGII inbound receiver auth/ARECF and
end-to-end e-CF emission pipeline (Tipo 31, 32 + RFCE, 33, 34).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from lxml import etree

from audit.models import AuditEvent
from contacts.models import Contact
from core.seed_demo import DEMO_ISSUER_RNC
from documents.models import Document
from ecf.dgii.services.mock_transport import MockDGIITransport
from ecf.dgii.xml_messages import ECFReferenceInfo
from ecf.models import DGIISubmissionJob, ECFDocument
from ecf.services.emission_pipeline import prepare_and_enqueue_ecf_emission
from ecf.services.submission_queue import claim_next_due_job, process_submission_job
from ecf.signing import (
    EphemeralTestSignerBackend,
    SigningDisabledError,
    extract_security_code,
    verify_xml_enveloped,
)
from fiscal.models import (
    BillingIndicator,
    FiscalDocumentType,
    FiscalIncomeType,
    PaymentType,
)
from invoicing.models import Invoice, InvoiceLine
from organizations.models import Organization


class InboundReceiverAuthAndARECFTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.sender_signer = EphemeralTestSignerBackend(common_name="Sender Emitter")

    def test_auth_endpoints_remain_503_disabled_by_default(self):
        self.assertEqual(self.client.get("/fe/autenticacion/api/semilla").status_code, 503)
        self.assertEqual(
            self.client.post(
                "/fe/autenticacion/api/validacioncertificado",
                data="<SemillaModel/>",
                content_type="application/xml",
            ).status_code,
            503,
        )

    @override_settings(
        ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS=True,
        ETAXFLOW_DGII_CERTIFIED_INBOUND_ACTIVE=True,
        ETAXFLOW_DGII_INBOUND_REQUIRE_AUTH=True,
        SIGNING_ENABLED=True,
        SIGNING_ALLOW_TEST_ONLY=True,
        ETAXFLOW_SIGNING_BACKEND="EPHEMERAL_TEST_ONLY",
    )
    def test_semilla_to_bearer_token_anti_replay_and_signed_arecf_flow(self):
        # 1. Request cryptographic single-use seed
        seed_resp = self.client.get("/fe/autenticacion/api/semilla")
        self.assertEqual(seed_resp.status_code, 200)
        self.assertIn("application/xml", seed_resp["Content-Type"])
        seed_xml = seed_resp.content
        root = etree.fromstring(seed_xml)
        self.assertEqual(root.tag, "SemillaModel")
        seed_val = root.findtext("valor")
        self.assertTrue(seed_val and len(seed_val) >= 20)

        # Raw seed must never be logged in AuditEvent metadata.
        seed_audit = AuditEvent.objects.filter(event_type="dgii_inbound_semilla_issued").latest("id")
        self.assertNotIn(seed_val, json.dumps(seed_audit.metadata))

        # 2. Unsigned seed must be rejected with 422
        unsigned_resp = self.client.post(
            "/fe/autenticacion/api/validacioncertificado",
            data=seed_xml,
            content_type="application/xml",
        )
        self.assertEqual(unsigned_resp.status_code, 422)

        # 3. Signed seed returns Bearer token
        signed_seed = self.sender_signer.sign_xml(seed_xml).signed_xml_bytes
        token_resp = self.client.post(
            "/fe/autenticacion/api/validacioncertificado",
            data=signed_seed,
            content_type="application/xml",
        )
        self.assertEqual(token_resp.status_code, 200)
        token_data = token_resp.json()
        bearer_token = token_data["token"]
        self.assertTrue(bearer_token and len(bearer_token) >= 32)
        self.assertIn("expira", token_data)
        self.assertIn("expedido", token_data)

        # Raw Bearer token must never be logged in AuditEvent metadata.
        tok_audit = AuditEvent.objects.filter(event_type="dgii_inbound_token_issued").latest("id")
        self.assertNotIn(bearer_token, json.dumps(tok_audit.metadata))

        # 4. Replaying the exact same signed seed must be rejected (401 anti-replay)
        replay_resp = self.client.post(
            "/fe/autenticacion/api/validacioncertificado",
            data=signed_seed,
            content_type="application/xml",
        )
        self.assertEqual(replay_resp.status_code, 401)
        self.assertEqual(replay_resp.json()["status"], "INVALID_OR_REPLAYED_SEED")

        # 5. Reception requires Bearer token when ETAXFLOW_DGII_INBOUND_REQUIRE_AUTH=True
        ecf_unsigned = (
            b"<ECF><Encabezado><IdDoc><TipoeCF>31</TipoeCF><eNCF>E310000000777</eNCF></IdDoc>"
            b"<Emisor><RNCEmisor>131000001</RNCEmisor></Emisor>"
            b"<Comprador><RNCComprador>131999999</RNCComprador></Comprador></Encabezado></ECF>"
        )
        ecf_signed = self.sender_signer.sign_xml(ecf_unsigned).signed_xml_bytes

        unauth_resp = self.client.post(
            "/fe/recepcion/api/ecf",
            data=ecf_signed,
            content_type="application/xml",
        )
        self.assertEqual(unauth_resp.status_code, 401)
        self.assertEqual(unauth_resp["WWW-Authenticate"], "Bearer")

        # 6. Authenticated valid signed ECF returns a cryptographically signed <ARECF> (Estado=0)
        ok_resp = self.client.post(
            "/fe/recepcion/api/ecf",
            data=ecf_signed,
            content_type="application/xml",
            HTTP_AUTHORIZATION=f"Bearer {bearer_token}",
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertIn("application/xml", ok_resp["Content-Type"])
        self.assertEqual(ok_resp["X-eTaxFlow-ARECF-Estado"], "0")
        arecf_valid, _, arecf_reason = verify_xml_enveloped(ok_resp.content, check_expiry=True)
        self.assertTrue(arecf_valid, arecf_reason)
        arecf_root = etree.fromstring(ok_resp.content)
        self.assertEqual(arecf_root.tag, "ARECF")
        self.assertEqual(arecf_root.findtext("DetalleAcusedeRecibo/Estado"), "0")
        self.assertEqual(arecf_root.findtext("DetalleAcusedeRecibo/RNCEmisor"), "131000001")
        self.assertEqual(arecf_root.findtext("DetalleAcusedeRecibo/RNCComprador"), "131999999")
        self.assertEqual(arecf_root.findtext("DetalleAcusedeRecibo/eNCF"), "E310000000777")

        # 7. Authenticated unsigned ECF returns a signed <ARECF> rejection (Estado=1, Motivo=2)
        rej_resp = self.client.post(
            "/fe/recepcion/api/ecf",
            data=ecf_unsigned,
            content_type="application/xml",
            HTTP_AUTHORIZATION=f"Bearer {bearer_token}",
        )
        self.assertEqual(rej_resp.status_code, 200)
        self.assertEqual(rej_resp["X-eTaxFlow-ARECF-Estado"], "1")
        rej_valid, _, rej_reason = verify_xml_enveloped(rej_resp.content, check_expiry=True)
        self.assertTrue(rej_valid, rej_reason)
        rej_root = etree.fromstring(rej_resp.content)
        self.assertEqual(rej_root.findtext("DetalleAcusedeRecibo/Estado"), "1")
        self.assertEqual(rej_root.findtext("DetalleAcusedeRecibo/CodigoMotivoNoRecibido"), "2")


class EmissionPipelineTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="pipeline-user", password="pw")
        self.issuer = Organization.objects.create(
            legal_name="BARREIRO CASANOVA CASTILLO TECHNOLOGIES, S.R.L.",
            commercial_name="BCC Technologies",
            rnc=DEMO_ISSUER_RNC,
            address="Santo Domingo, DN",
            email="facturacion@bcc.example.invalid",
        )
        self.customer = Contact.objects.create(
            contact_type="CLIENT",
            legal_name="Cliente Empresarial SRL",
            rnc_or_id="131000099",
            address="Av. Winston Churchill",
            email="compras@cliente.example.invalid",
        )
        self.ft31, _ = FiscalDocumentType.objects.get_or_create(
            code="31", defaults={"name": "Factura de Credito Fiscal Electronica"}
        )
        self.ft32, _ = FiscalDocumentType.objects.get_or_create(
            code="32", defaults={"name": "Factura de Consumo Electronica"}
        )
        self.ft33, _ = FiscalDocumentType.objects.get_or_create(
            code="33", defaults={"name": "Nota de Debito Electronica"}
        )
        self.ft34, _ = FiscalDocumentType.objects.get_or_create(
            code="34", defaults={"name": "Nota de Credito Electronica"}
        )
        self.income_type, _ = FiscalIncomeType.objects.get_or_create(
            code="01", defaults={"name": "Ingresos por operaciones"}
        )
        self.payment_type, _ = PaymentType.objects.get_or_create(
            code="1", defaults={"name": "Contado"}
        )
        self.ind1, _ = BillingIndicator.objects.get_or_create(
            code="1", defaults={"name": "ITBIS 18%"}
        )
        self.signer = EphemeralTestSignerBackend()
        self.fixed_sig_dt = datetime(2026, 12, 21, 18, 0, 0, tzinfo=timezone.utc)

    def _make_invoice(
        self,
        *,
        fiscal_type: FiscalDocumentType,
        encf: str,
        internal_code: str,
        unit_price: Decimal = Decimal("1000.00"),
        issue_date: date = date(2026, 12, 21),
        customer: Contact | None = None,
    ) -> Invoice:
        inv = Invoice.objects.create(
            issuer=self.issuer,
            customer=customer,
            invoice_direction="OUTBOUND",
            lifecycle_status="APPROVED",
            fiscal_document_type_ref=fiscal_type,
            income_type=self.income_type,
            payment_type=self.payment_type,
            official_encf=encf,
            sequence_expiration_date=date(2027, 12, 31) if fiscal_type.code in {"31", "33"} else None,
            currency="DOP",
            issue_date=issue_date,
            created_by=self.user,
            internal_code=internal_code,
        )
        InvoiceLine.objects.create(
            invoice=inv,
            line_order=1,
            item_name_snapshot="Servicio Tecnico",
            description="Servicio Tecnico Especializado",
            quantity=Decimal("1.00"),
            unit_price=unit_price,
            tax_rate=Decimal("18.00"),
            billing_indicator=self.ind1,
        )
        inv.refresh_from_db()
        return inv

    def test_pipeline_fails_closed_when_signing_disabled_leaving_zero_artifacts(self):
        inv = self._make_invoice(
            fiscal_type=self.ft31,
            encf="E310000001001",
            internal_code="BCC-AR-2026-090001",
            customer=self.customer,
        )
        with self.assertRaises(SigningDisabledError):
            prepare_and_enqueue_ecf_emission(inv, actor=self.user)

        self.assertEqual(Document.objects.filter(related_invoice=inv).count(), 0)
        self.assertFalse(ECFDocument.objects.filter(invoice=inv).exists())
        self.assertEqual(DGIISubmissionJob.objects.count(), 0)

    def test_tipo31_end_to_end_sign_vault_enqueue_and_mock_submit(self):
        inv = self._make_invoice(
            fiscal_type=self.ft31,
            encf="E310000001002",
            internal_code="BCC-AR-2026-090002",
            customer=self.customer,
        )
        res = prepare_and_enqueue_ecf_emission(
            inv,
            actor=self.user,
            signer=self.signer,
            dgii_environment="CERTIFICATION",
            signature_datetime=self.fixed_sig_dt,
        )
        self.assertEqual(res.ecf_type, "31")
        self.assertFalse(res.is_rfce_flow)
        self.assertIsNone(res.signed_rfce_document)
        self.assertEqual(len(res.security_code), 6)
        self.assertIn("certecf/ConsultaTimbre?", res.qr_url)
        self.assertTrue(res.submission_job_created)
        self.assertEqual(res.submission_job.job_type, "SUBMIT_ECF")

        with res.ecf_document.xml_signed_file.open("rb") as fh:
            signed_bytes = fh.read()
        valid, _, reason = verify_xml_enveloped(signed_bytes, check_expiry=True)
        self.assertTrue(valid, reason)
        self.assertEqual(extract_security_code(signed_bytes), res.security_code)

        # Drain queued job with MockDGIITransport -> TrackId + POLL_STATUS auto-enqueued.
        claimed = claim_next_due_job()
        self.assertEqual(claimed.pk, res.submission_job.pk)
        processed = process_submission_job(claimed, transport=MockDGIITransport())
        self.assertEqual(processed.status, "SUCCEEDED")
        res.ecf_document.refresh_from_db()
        self.assertTrue(res.ecf_document.dgii_track_id.startswith("MOCK-TRACK-"))
        self.assertTrue(
            DGIISubmissionJob.objects.filter(
                ecf_document=res.ecf_document,
                job_type="POLL_STATUS",
            ).exists()
        )

    def test_tipo32_below_250k_generates_signed_ecf_and_rfce_with_idempotent_queue(self):
        consumer = Contact.objects.create(
            contact_type="CLIENT",
            legal_name="Consumidor Final",
            rnc_or_id="",
        )
        inv = self._make_invoice(
            fiscal_type=self.ft32,
            encf="E320000001003",
            internal_code="BCC-AR-2026-090003",
            unit_price=Decimal("500.00"),
            customer=consumer,
        )
        res = prepare_and_enqueue_ecf_emission(
            inv,
            actor=self.user,
            signer=self.signer,
            dgii_environment="CERTIFICATION",
            signature_datetime=self.fixed_sig_dt,
        )
        self.assertTrue(res.is_rfce_flow)
        self.assertIsNotNone(res.signed_rfce_document)
        self.assertIn("certecf/ConsultaTimbreFC?", res.qr_url)

        # Full signed <ECF> stored in Document vault, while submission file is signed <RFCE>.
        with res.signed_xml_document.file.open("rb") as fh:
            full_ecf = fh.read()
        with res.ecf_document.xml_signed_file.open("rb") as fh:
            submitted_rfce = fh.read()

        self.assertEqual(etree.fromstring(full_ecf).tag, "ECF")
        self.assertEqual(etree.fromstring(submitted_rfce).tag, "RFCE")
        self.assertTrue(verify_xml_enveloped(full_ecf)[0])
        self.assertTrue(verify_xml_enveloped(submitted_rfce)[0])
        self.assertEqual(
            etree.fromstring(submitted_rfce).findtext("Encabezado/CodigoSeguridadeCF"),
            res.security_code,
        )

        # Re-running with same signature_datetime reuses the idempotent submission job.
        res2 = prepare_and_enqueue_ecf_emission(
            inv,
            actor=self.user,
            signer=self.signer,
            dgii_environment="CERTIFICATION",
            signature_datetime=self.fixed_sig_dt,
        )
        self.assertFalse(res2.submission_job_created)
        self.assertEqual(res2.submission_job.pk, res.submission_job.pk)

    def test_tipo33_and_tipo34_pipeline_with_reference(self):
        inv33 = self._make_invoice(
            fiscal_type=self.ft33,
            encf="E330000001004",
            internal_code="BCC-AR-2026-090004",
            customer=self.customer,
        )
        ref = ECFReferenceInfo(
            ncf_modificado="E310000001002",
            fecha_ncf_modificado=date(2026, 10, 1),
            codigo_modificacion="3",
            razon_modificacion="Ajuste de monto",
        )
        res33 = prepare_and_enqueue_ecf_emission(
            inv33,
            reference=ref,
            signer=self.signer,
            signature_datetime=self.fixed_sig_dt,
        )
        with res33.ecf_document.xml_signed_file.open("rb") as fh:
            xml33 = fh.read()
        self.assertTrue(verify_xml_enveloped(xml33)[0])
        self.assertEqual(etree.fromstring(xml33).findtext("InformacionReferencia/NCFModificado"), "E310000001002")

        inv34 = self._make_invoice(
            fiscal_type=self.ft34,
            encf="E340000001005",
            internal_code="BCC-AR-2026-090005",
            customer=self.customer,
            issue_date=date(2026, 12, 21),
        )
        res34 = prepare_and_enqueue_ecf_emission(
            inv34,
            reference=ref,
            signer=self.signer,
            signature_datetime=self.fixed_sig_dt,
        )
        with res34.ecf_document.xml_signed_file.open("rb") as fh:
            xml34 = fh.read()
        self.assertTrue(verify_xml_enveloped(xml34)[0])
        # > 30 days since 2026-10-01 -> IndicadorNotaCredito == "1"
        self.assertEqual(etree.fromstring(xml34).findtext("Encabezado/IdDoc/IndicadorNotaCredito"), "1")

    def test_emit_ecf_pipeline_management_command_safety_and_json_output(self):
        inv = self._make_invoice(
            fiscal_type=self.ft31,
            encf="E310000001006",
            internal_code="BCC-AR-2026-090006",
            customer=self.customer,
        )
        # Fails closed when signing is disabled
        with self.assertRaises(CommandError):
            call_command("emit_ecf_pipeline", internal_code=inv.internal_code)

        # Blocks ephemeral signer without SIGNING_ALLOW_TEST_ONLY=True
        with self.assertRaises(CommandError):
            call_command(
                "emit_ecf_pipeline",
                internal_code=inv.internal_code,
                allow_demo_encf=True,
                ephemeral_test_signer=True,
            )

        with override_settings(SIGNING_ALLOW_TEST_ONLY=True):
            out = StringIO()
            call_command(
                "emit_ecf_pipeline",
                internal_code=inv.internal_code,
                allow_demo_encf=True,
                ephemeral_test_signer=True,
                as_json=True,
                stdout=out,
            )
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["official_encf"], "E310000001006")
            self.assertEqual(payload["ecf_type"], "31")
            self.assertEqual(len(payload["security_code"]), 6)
            self.assertIsNotNone(payload["submission_job_id"])
