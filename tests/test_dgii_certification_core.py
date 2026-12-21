"""Offline unit & integration tests for DGII certification core components.

Covers:
- Enveloped RSA-SHA256 XMLDSig signing & cryptographic verification (no openssl CLI)
- PKCS#12 keystore loading with indirect env-var passphrase & redaction
- Fail-closed HttpDGIITransport (Semilla -> signed Semilla -> cached Token -> Reception -> Status -> ACECF)
- ARECF & ACECF XML message builders
- Enforced inbound security controls on /fe/* (429, 415, 413, 400, 422, 200)
- PostgreSQL-backed DGIISubmissionJob queue, polling, retries, and contingency hold
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings

from audit.models import AuditEvent
from contacts.models import Contact
from core.seed_demo import DEMO_ISSUER_RNC
from ecf.dgii.services.contracts import (
    AuthenticationRequest,
    DGIIServiceConfiguration,
    ReceptionRequest,
)
from ecf.dgii.services.http_transport import (
    DGIITransportDisabledError,
    DGIITransportError,
    HttpDGIITransport,
)
from ecf.dgii.services.mock_transport import MockDGIITransport
from ecf.dgii.xml_messages import (
    ACECFPayload,
    ARECFPayload,
    build_acecf_xml,
    build_arecf_xml,
)
from ecf.models import DGIISubmissionJob, ECFDocument
from ecf.services.submission_queue import (
    claim_next_due_job,
    enqueue_submission_job,
    process_submission_job,
)
from ecf.signing import (
    DisabledSignerBackend,
    EphemeralTestSignerBackend,
    PKCS12FileSignerBackend,
    SignerError,
    SigningDisabledError,
    extract_security_code,
    get_configured_signer,
    verify_xml_enveloped,
)
from invoicing.models import Invoice
from organizations.models import Organization


class XMLDSigSignerTests(TestCase):
    def test_default_signer_fails_closed(self):
        signer = get_configured_signer()
        self.assertIsInstance(signer, DisabledSignerBackend)
        with self.assertRaises(SigningDisabledError):
            signer.sign_xml(b"<ECF><Test>1</Test></ECF>")

    def test_ephemeral_signer_signs_verifies_and_detects_tampering(self):
        signer = EphemeralTestSignerBackend()
        result = signer.sign_xml(b"<ECF><Encabezado><eNCF>E310000000001</eNCF></Encabezado></ECF>")

        valid, meta, reason = verify_xml_enveloped(result.signed_xml_bytes, check_expiry=True)
        self.assertTrue(valid)
        self.assertEqual(reason, "VALID")
        self.assertIsNotNone(meta)
        self.assertEqual(meta.fingerprint_sha256, result.certificate_fingerprint_sha256)
        self.assertEqual(len(result.security_code), 6)
        self.assertEqual(extract_security_code(result.signed_xml_bytes), result.security_code)

        # Tampering with signed XML content must invalidate the digest.
        tampered = result.signed_xml_bytes.replace(b"E310000000001", b"E310000000002")
        tampered_valid, _, tampered_reason = verify_xml_enveloped(tampered)
        self.assertFalse(tampered_valid)
        self.assertEqual(tampered_reason, "DIGEST_MISMATCH")

        # Refuses double signing.
        with self.assertRaises(SignerError):
            signer.sign_xml(result.signed_xml_bytes)

    def test_pkcs12_signer_loads_via_env_passphrase_and_redacts_errors(self):
        ephemeral = EphemeralTestSignerBackend()
        p12_bytes = pkcs12.serialize_key_and_certificates(
            name=b"etaxflow-test",
            key=ephemeral._private_key,
            cert=ephemeral._certificate,
            cas=None,
            encryption_algorithm=serialization.BestAvailableEncryption(b"s3cr3t-passphrase"),
        )
        p12_path = Path(self.settings_media_tmp()) / "test_bundle.p12"
        p12_path.write_bytes(p12_bytes)

        with patch.dict(os.environ, {"TEST_P12_PASS": "s3cr3t-passphrase"}):
            signer = PKCS12FileSignerBackend(
                cert_path=p12_path,
                passphrase_env_var="TEST_P12_PASS",
            )
            signed = signer.sign_xml(b"<SemillaModel><valor>abc</valor></SemillaModel>")
            valid, _, reason = verify_xml_enveloped(signed.signed_xml_bytes)
            self.assertTrue(valid)
            self.assertEqual(reason, "VALID")

        with patch.dict(os.environ, {"TEST_P12_PASS": "wrong-passphrase-never-leak"}):
            bad_signer = PKCS12FileSignerBackend(
                cert_path=p12_path,
                passphrase_env_var="TEST_P12_PASS",
            )
            with self.assertRaises(SignerError) as ctx:
                bad_signer.sign_xml(b"<ECF/>")
            self.assertNotIn("wrong-passphrase-never-leak", str(ctx.exception))
            self.assertNotIn("test_bundle.p12", str(ctx.exception))

    def settings_media_tmp(self) -> Path:
        from django.conf import settings

        path = Path(settings.MEDIA_ROOT)
        path.mkdir(parents=True, exist_ok=True)
        return path


class HttpDGIITransportTests(TestCase):
    def setUp(self):
        cache.clear()
        self.signer = EphemeralTestSignerBackend()
        self.live_config = DGIIServiceConfiguration(
            environment="CERTIFICATION",
            software_name="eTaxFlow",
            software_version="0.1.0",
            software_type="PROPIO",
            url_autenticacion="https://ecf.dgii.gov.do/certecf/autenticacion",
            url_recepcion="https://ecf.dgii.gov.do/certecf/recepcion/api/facturaselectronicas",
            url_aprobacion_comercial="https://ecf.dgii.gov.do/certecf/aprobacioncomercial/api/aprobacioncomercial",
            live_transport_enabled=True,
        )

    def test_refuses_disabled_or_non_https_configuration(self):
        disabled = DGIIServiceConfiguration(
            environment="CERTIFICATION",
            url_autenticacion="https://ecf.dgii.gov.do/certecf/autenticacion",
            url_recepcion="https://ecf.dgii.gov.do/certecf/recepcion",
            live_transport_enabled=False,
        )
        with self.assertRaises(DGIITransportDisabledError):
            HttpDGIITransport(configuration=disabled, signer=self.signer)

        insecure = DGIIServiceConfiguration(
            environment="CERTIFICATION",
            url_autenticacion="http://insecure.example.invalid/auth",
            url_recepcion="https://ecf.dgii.gov.do/certecf/recepcion",
            live_transport_enabled=True,
        )
        with self.assertRaises(DGIITransportDisabledError):
            HttpDGIITransport(configuration=insecure, signer=self.signer)

    def test_full_semilla_token_cache_reception_status_and_approval_flow(self):
        calls = {"semilla": 0, "validar": 0, "recepcion": 0, "consulta": 0, "aprobacion": 0}
        expira = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith("/api/autenticacion/semilla"):
                calls["semilla"] += 1
                return httpx.Response(
                    200,
                    content=b"<SemillaModel><valor>SEED-123</valor><fecha>2026-12-21T16:00:00Z</fecha></SemillaModel>",
                    headers={"Content-Type": "application/xml"},
                )
            if path.endswith("/api/autenticacion/validarsemilla"):
                calls["validar"] += 1
                # Verify that the uploaded semilla XML actually carries a valid XMLDSig.
                body = request.read()
                start = body.index(b"<?xml")
                end = body.index(b"</SemillaModel>") + len(b"</SemillaModel>")
                valid, _, reason = verify_xml_enveloped(body[start:end])
                assert valid, f"Signed semilla invalid: {reason}"
                return httpx.Response(200, json={"token": "DGII-CERT-TOKEN-XYZ", "expira": expira})
            if path.endswith("/api/facturaselectronicas"):
                calls["recepcion"] += 1
                assert request.headers.get("Authorization") == "Bearer DGII-CERT-TOKEN-XYZ"
                return httpx.Response(
                    200,
                    json={"trackId": "DGII-TRACK-999", "estado": "Recibido", "mensaje": "Recibido"},
                )
            if path.endswith("/consultaresultado"):
                calls["consulta"] += 1
                assert request.headers.get("Authorization") == "Bearer DGII-CERT-TOKEN-XYZ"
                assert request.url.params.get("trackid") == "DGII-TRACK-999"
                return httpx.Response(
                    200,
                    json={
                        "trackId": "DGII-TRACK-999",
                        "estado": "Aceptado",
                        "mensajes": [{"valor": "e-CF aceptado"}],
                    },
                )
            if path.endswith("/api/aprobacioncomercial"):
                calls["aprobacion"] += 1
                assert request.headers.get("Authorization") == "Bearer DGII-CERT-TOKEN-XYZ"
                return httpx.Response(200, json={"estado": "Aceptado", "mensaje": "ACECF recibido"})
            return httpx.Response(404)

        transport = HttpDGIITransport(
            configuration=self.live_config,
            signer=self.signer,
            http_transport=httpx.MockTransport(handler),
        )

        # First auth fetches semilla + validates signed semilla.
        auth1 = transport.authenticate(
            AuthenticationRequest(software_name="eTaxFlow", software_version="0.1.0", software_type="PROPIO")
        )
        self.assertEqual(auth1.access_token, "DGII-CERT-TOKEN-XYZ")
        self.assertFalse(auth1.mock)

        # Reception & status reuse the cached Bearer token (semilla called only once!).
        signed_ecf = self.signer.sign_xml(b"<ECF><Encabezado/></ECF>").signed_xml_bytes
        rec = transport.submit_reception(
            ReceptionRequest(xml_bytes=signed_ecf, invoice_internal_code="BCC-AR-2026-000010")
        )
        self.assertEqual(rec.track_id, "DGII-TRACK-999")
        self.assertFalse(rec.mock)

        status = transport.consult_status("DGII-TRACK-999")
        self.assertEqual(status.status, "ACCEPTED")
        self.assertIn("aceptado", status.status_message.lower())

        acecf_xml = build_acecf_xml(
            ACECFPayload(
                rnc_emisor="131000001",
                encf="E310000000001",
                fecha_emision=date(2026, 12, 21),
                monto_total=Decimal("1180.00"),
                rnc_comprador="131000002",
                estado="1",
            )
        )
        signed_acecf = self.signer.sign_xml(acecf_xml).signed_xml_bytes
        approval = transport.commercial_approval(
            "DGII-TRACK-999",
            approved=True,
            signed_acecf_bytes=signed_acecf,
        )
        self.assertEqual(approval.status, "ACCEPTED")
        self.assertEqual(calls, {"semilla": 1, "validar": 1, "recepcion": 1, "consulta": 1, "aprobacion": 1})


class ARECFAndACECFBuilderTests(TestCase):
    def test_arecf_and_acecf_build_and_sign_cleanly(self):
        signer = EphemeralTestSignerBackend()

        arecf = build_arecf_xml(
            ARECFPayload(
                rnc_emisor="131000001",
                rnc_comprador="131000002",
                encf="E310000000001",
                estado="0",
            )
        )
        self.assertIn(b"<ARECF>", arecf)
        self.assertIn(b"<Estado>0</Estado>", arecf)
        signed_arecf = signer.sign_xml(arecf)
        valid, _, _ = verify_xml_enveloped(signed_arecf.signed_xml_bytes)
        self.assertTrue(valid)

        with self.assertRaises(ValueError):
            build_arecf_xml(
                ARECFPayload(
                    rnc_emisor="131000001",
                    rnc_comprador="131000002",
                    encf="E310000000001",
                    estado="1",
                )
            )

        acecf = build_acecf_xml(
            ACECFPayload(
                rnc_emisor="131000001",
                encf="E310000000001",
                fecha_emision=date(2026, 12, 21),
                monto_total=Decimal("500.00"),
                rnc_comprador="131000002",
                estado="2",
                detalle_motivo_rechazo="Monto incorrecto",
            )
        )
        self.assertIn(b"<DetalleMotivoRechazo>Monto incorrecto</DetalleMotivoRechazo>", acecf)
        signed_acecf = signer.sign_xml(acecf)
        valid2, _, _ = verify_xml_enveloped(signed_acecf.signed_xml_bytes)
        self.assertTrue(valid2)


class InboundSecurityEnforcementTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.signer = EphemeralTestSignerBackend()

    @override_settings(
        ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS=True,
        ETAXFLOW_DGII_CERTIFIED_INBOUND_ACTIVE=True,
        ETAXFLOW_DGII_INBOUND_MAX_BODY_BYTES=10240,
        ETAXFLOW_DGII_INBOUND_RATE_LIMIT_PER_MIN=3,
    )
    def test_enforces_content_type_size_signature_and_rate_limit_when_enabled(self):
        url = "/fe/recepcion/api/ecf"

        # 415 Unsupported Media Type
        r_ct = self.client.post(url, data='{"x":1}', content_type="application/json")
        self.assertEqual(r_ct.status_code, 415)

        # 413 Payload Too Large
        r_big = self.client.post(url, data="<ECF>" + ("A" * 12000) + "</ECF>", content_type="application/xml")
        self.assertEqual(r_big.status_code, 413)

        # 422 Unsigned ECF rejected + redacted AuditEvent recorded
        r_unsigned = self.client.post(url, data="<ECF><IdDoc/></ECF>", content_type="application/xml")
        self.assertEqual(r_unsigned.status_code, 422)
        self.assertEqual(r_unsigned.json()["status"], "INVALID_SIGNATURE")

        # 429 Rate limited on 4th request within same minute bucket
        r_rl = self.client.post(url, data="<ECF/>", content_type="application/xml")
        self.assertEqual(r_rl.status_code, 429)
        self.assertIn("Retry-After", r_rl)

    @override_settings(
        ETAXFLOW_ENABLE_PUBLIC_DGII_ENDPOINTS=True,
        ETAXFLOW_DGII_CERTIFIED_INBOUND_ACTIVE=True,
        ETAXFLOW_DGII_INBOUND_RATE_LIMIT_PER_MIN=60,
    )
    def test_accepts_cryptographically_signed_ecf_and_records_redacted_audit(self):
        signed = self.signer.sign_xml(b"<ECF><Encabezado><eNCF>E310000000001</eNCF></Encabezado></ECF>")
        resp = self.client.post(
            "/fe/recepcion/api/ecf",
            data=signed.signed_xml_bytes,
            content_type="application/xml",
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "RECEIVED")
        self.assertTrue(body["signature_verified"])
        event = AuditEvent.objects.filter(event_type="dgii_inbound_recepcion_ecf").latest("id")
        self.assertNotIn("<ECF>", json.dumps(event.metadata))
        self.assertTrue(event.metadata["signature_valid"])


class DGIISubmissionQueueTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="queue-tester", password="pw")
        self.issuer = Organization.objects.create(legal_name="BCC", rnc=DEMO_ISSUER_RNC)
        self.customer = Contact.objects.create(
            contact_type="CLIENT",
            legal_name="Queue Client",
            rnc_or_id="131000055",
        )
        self.invoice = Invoice.objects.create(
            issuer=self.issuer,
            customer=self.customer,
            invoice_direction="OUTBOUND",
            lifecycle_status="APPROVED",
            currency="DOP",
            issue_date="2026-12-21",
            created_by=self.user,
            internal_code="BCC-AR-2026-009500",
        )
        self.ecf = ECFDocument.objects.create(invoice=self.invoice, ecf_type="31")
        self.ecf.xml_unsigned_file.save("unsigned.xml", ContentFile(b"<ECF><Test>1</Test></ECF>"), save=True)
        self.signer = EphemeralTestSignerBackend()

    def test_enqueue_submit_auto_poll_and_contingency_flow(self):
        job1, created1 = enqueue_submission_job(
            ecf_document=self.ecf,
            job_type="SUBMIT_ECF",
            idempotency_key="submit:bcc-9500",
            max_attempts=2,
        )
        job2, created2 = enqueue_submission_job(
            ecf_document=self.ecf,
            job_type="SUBMIT_ECF",
            idempotency_key="submit:bcc-9500",
        )
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(job1.pk, job2.pk)

        transport = MockDGIITransport()
        claimed = claim_next_due_job()
        self.assertEqual(claimed.pk, job1.pk)
        done = process_submission_job(claimed, transport=transport, signer=self.signer)
        self.assertEqual(done.status, "SUCCEEDED")
        self.assertTrue(done.track_id.startswith("MOCK-TRACK-"))

        self.ecf.refresh_from_db()
        self.assertEqual(self.ecf.dgii_track_id, done.track_id)
        self.assertTrue(
            DGIISubmissionJob.objects.filter(
                ecf_document=self.ecf,
                job_type="POLL_STATUS",
                track_id=done.track_id,
            ).exists()
        )

    def test_exhausted_retryable_errors_enter_contingency_hold(self):
        job, _ = enqueue_submission_job(
            ecf_document=self.ecf,
            job_type="SUBMIT_ECF",
            idempotency_key="submit:contingency-1",
            max_attempts=2,
        )

        class FlakyTransport:
            def submit_reception(self, request):
                raise DGIITransportError("DGII 503 outage", code="DGII_HTTP_503", retryable=True)

        j1 = claim_next_due_job()
        j1 = process_submission_job(j1, transport=FlakyTransport(), signer=self.signer, base_backoff_seconds=1)
        self.assertEqual(j1.status, "RETRY_SCHEDULED")
        self.assertIsNotNone(j1.next_attempt_at)

        # Force due immediately and fail second attempt -> CONTINGENCY_HOLD.
        DGIISubmissionJob.objects.filter(pk=j1.pk).update(
            next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=5)
        )
        j2 = claim_next_due_job()
        j2 = process_submission_job(j2, transport=FlakyTransport(), signer=self.signer, base_backoff_seconds=1)
        self.assertEqual(j2.status, "CONTINGENCY_HOLD")

    def test_process_dgii_queue_command_blocks_live_by_default_and_works_with_mock(self):
        with self.assertRaises(CommandError):
            call_command("process_dgii_queue")

        self.ecf.xml_signed_file.save("signed.xml", ContentFile(b"<ECF><Signed/></ECF>"), save=True)
        enqueue_submission_job(
            ecf_document=self.ecf,
            job_type="SUBMIT_ECF",
            idempotency_key="submit:cmd-mock-1",
        )
        out = StringIO()
        call_command("process_dgii_queue", use_mock=True, as_json=True, stdout=out)
        report = json.loads(out.getvalue())
        self.assertEqual(report["processed_count"], 1)
        self.assertTrue(report["mock"])
        self.assertEqual(report["jobs"][0]["status"], "SUCCEEDED")
