"""Controlled end-to-end e-CF emission pipeline service.

Orchestrates:
1. Invoice & fiscal-type validation (Tipo 31, 32, 33, 34; plus RFCE for Tipo 32 < RD$250k)
2. Fail-closed signer readiness check (raises ``SigningDisabledError`` when disabled)
3. Deterministic e-CF XML generation & Enveloped RSA-SHA256 XMLDSig signing
4. Idempotent vault persistence (signed XML, optional signed RFCE, vector QR RI PDF)
5. ``ECFDocument`` metadata & artifact synchronization
6. Idempotent ``DGIISubmissionJob`` (``SUBMIT_ECF``) enqueueing on the PostgreSQL queue
7. Redacted ``AuditEvent`` recording (never stores raw XML or key material in metadata)
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from audit.services import record_audit_event
from documents.models import Document
from documents.services import store_generated_invoice_document
from ecf.dgii.xml_messages import (
    ECFReferenceInfo,
    RFCE_MAX_AMOUNT_DOP,
    build_rfce_xml,
    build_tipo31_xml,
    build_tipo32_xml,
    build_tipo33_xml,
    build_tipo34_xml,
)
from ecf.models import DGIISubmissionJob, ECFDocument
from ecf.printed.ri_pdf import generate_dgii_ri_document
from ecf.services.submission_queue import enqueue_submission_job
from ecf.signing import SignerBackend, get_configured_signer
from ecf.signing.xmldsig import RSA_SHA256, SHA256
from invoicing.models import Invoice

SUPPORTED_PIPELINE_ECF_TYPES = frozenset({"31", "32", "33", "34"})


@dataclass(frozen=True)
class EmissionPipelineResult:
    invoice_internal_code: str
    official_encf: str
    ecf_type: str
    ecf_document: ECFDocument
    signed_xml_document: Document
    signed_rfce_document: Document | None
    ri_pdf_document: Document
    qr_url: str
    security_code: str
    certificate_fingerprint: str
    submission_job: DGIISubmissionJob | None
    submission_job_created: bool
    is_rfce_flow: bool
    dgii_environment: str


def _map_ecf_environment(env_name: str) -> str:
    normalized = (env_name or "").strip().upper()
    if normalized in {"PRODUCTION", "PROD", "ECF"}:
        return "PRODUCTION"
    if normalized in {"CERTIFICATION", "CERTECF"}:
        return "CERTIFICATION"
    if normalized in {"PRE_CERTIFICATION", "PRECERT", "TESTECF"}:
        return "PRE_CERTIFICATION"
    return "DEV"


def _map_signing_mode(backend_name: str) -> str:
    normalized = (backend_name or "").strip().upper()
    if normalized in {"PKCS12_FILE", "PEM_FILE"}:
        return "EXTERNAL_FUTURE_SERVICE"
    return "PLACEHOLDER_ONLY"


def _build_unsigned_ecf_xml(
    invoice: Invoice,
    *,
    ecf_type: str,
    signature_datetime: datetime,
    reference: ECFReferenceInfo | None,
    indicador_nota_credito: str | None,
    allow_demo_encf: bool,
) -> bytes:
    if ecf_type == "31":
        return build_tipo31_xml(
            invoice,
            signature_datetime=signature_datetime,
            allow_demo_encf=allow_demo_encf,
        )
    if ecf_type == "32":
        return build_tipo32_xml(
            invoice,
            signature_datetime=signature_datetime,
            allow_demo_encf=allow_demo_encf,
        )
    if ecf_type == "33":
        return build_tipo33_xml(
            invoice,
            reference=reference,
            signature_datetime=signature_datetime,
            allow_demo_encf=allow_demo_encf,
        )
    if ecf_type == "34":
        return build_tipo34_xml(
            invoice,
            reference=reference,
            indicador_nota_credito=indicador_nota_credito,
            signature_datetime=signature_datetime,
            allow_demo_encf=allow_demo_encf,
        )
    raise ValidationError(
        f"Unsupported e-CF type {ecf_type!r}; expected one of {sorted(SUPPORTED_PIPELINE_ECF_TYPES)}."
    )


def prepare_and_enqueue_ecf_emission(
    invoice: Invoice,
    *,
    actor=None,
    reference: ECFReferenceInfo | None = None,
    indicador_nota_credito: str | None = None,
    dgii_environment: str | None = None,
    signer: SignerBackend | None = None,
    signature_datetime: datetime | None = None,
    allow_demo_encf: bool = False,
    auto_enqueue: bool = True,
    max_attempts: int = 5,
) -> EmissionPipelineResult:
    """Validate, build, sign, vault, and enqueue an invoice for DGII submission.

    Fails closed with ``SigningDisabledError`` if signing is not explicitly
    enabled (unless an explicit ``signer`` is supplied by the caller).
    """
    if invoice is None:
        raise ValidationError("Invoice must be provided.")

    ecf_type = str(getattr(invoice.fiscal_document_type_ref, "code", "") or "")
    if ecf_type not in SUPPORTED_PIPELINE_ECF_TYPES:
        raise ValidationError(
            f"Unsupported e-CF type {ecf_type!r}; expected one of {sorted(SUPPORTED_PIPELINE_ECF_TYPES)}."
        )

    active_signer = signer or get_configured_signer()
    # Fail fast before writing any files if signing is disabled or keystore is invalid.
    cert_meta = active_signer.get_certificate_metadata()

    env_name = (
        dgii_environment
        or getattr(settings, "DGII_ENVIRONMENT", "CERTIFICATION")
        or "CERTIFICATION"
    ).strip()
    mapped_env = _map_ecf_environment(env_name)
    sig_dt = signature_datetime or timezone.now()

    unsigned_ecf_bytes = _build_unsigned_ecf_xml(
        invoice,
        ecf_type=ecf_type,
        signature_datetime=sig_dt,
        reference=reference,
        indicador_nota_credito=indicador_nota_credito,
        allow_demo_encf=allow_demo_encf,
    )
    signed_ecf = active_signer.sign_xml(unsigned_ecf_bytes)

    is_rfce = ecf_type == "32" and Decimal(invoice.grand_total) < RFCE_MAX_AMOUNT_DOP
    signed_rfce_bytes: bytes | None = None
    if is_rfce:
        unsigned_rfce_bytes = build_rfce_xml(
            invoice,
            codigo_seguridad_ecf=signed_ecf.security_code,
            allow_demo_encf=allow_demo_encf,
        )
        signed_rfce = active_signer.sign_xml(unsigned_rfce_bytes)
        signed_rfce_bytes = signed_rfce.signed_xml_bytes

    signed_xml_doc, _ = store_generated_invoice_document(
        invoice=invoice,
        payload_bytes=signed_ecf.signed_xml_bytes,
        filename=f"ecf-signed-{invoice.official_encf}.xml",
        internal_code_prefix="ECFXML",
        document_kind="XML",
        mime_type="application/xml",
        audit_event_type="dgii_ecf_signed_xml_stored",
        audit_message=f"Signed e-CF Tipo {ecf_type} XML stored for {invoice.internal_code}",
        audit_metadata_builder=lambda doc: {
            "document_id": doc.pk,
            "document_internal_code": doc.internal_code,
            "official_encf": invoice.official_encf,
            "ecf_type": ecf_type,
            "sha256": doc.sha256_hash,
            "security_code": signed_ecf.security_code,
            "certificate_fingerprint": signed_ecf.certificate_fingerprint_sha256,
        },
        created_by=actor,
        match_original_filename=True,
    )

    signed_rfce_doc: Document | None = None
    if signed_rfce_bytes is not None:
        signed_rfce_doc, _ = store_generated_invoice_document(
            invoice=invoice,
            payload_bytes=signed_rfce_bytes,
            filename=f"rfce-signed-{invoice.official_encf}.xml",
            internal_code_prefix="RFCEXML",
            document_kind="XML",
            mime_type="application/xml",
            audit_event_type="dgii_rfce_signed_xml_stored",
            audit_message=f"Signed RFCE XML stored for {invoice.internal_code}",
            audit_metadata_builder=lambda doc: {
                "document_id": doc.pk,
                "document_internal_code": doc.internal_code,
                "official_encf": invoice.official_encf,
                "ecf_type": ecf_type,
                "sha256": doc.sha256_hash,
                "security_code_ecf": signed_ecf.security_code,
            },
            created_by=actor,
            match_original_filename=True,
        )

    ri_pdf_doc, _, qr_url = generate_dgii_ri_document(
        invoice,
        security_code=signed_ecf.security_code,
        signature_datetime=sig_dt,
        dgii_environment=mapped_env,
        created_by=actor,
        allow_demo_encf=allow_demo_encf,
    )

    with ri_pdf_doc.file.open("rb") as fh:
        ri_pdf_bytes = fh.read()

    # For Tipo 32 < RD$250k, DGII expects the signed <RFCE> payload for submission
    # while the full signed <ECF> stays archived in the Document vault.
    submission_xml_bytes = signed_rfce_bytes if signed_rfce_bytes is not None else signed_ecf.signed_xml_bytes
    submission_filename = (
        f"rfce-signed-{invoice.official_encf}.xml"
        if signed_rfce_bytes is not None
        else f"ecf-signed-{invoice.official_encf}.xml"
    )
    submission_sha256 = hashlib.sha256(submission_xml_bytes).hexdigest()

    now = timezone.now()
    with transaction.atomic():
        ecf_doc, _ = ECFDocument.objects.get_or_create(
            invoice=invoice,
            defaults={
                "ecf_type": ecf_type,
                "environment": _map_ecf_environment(env_name),
            },
        )
        ecf_doc.ecf_type = ecf_type
        ecf_doc.environment = _map_ecf_environment(env_name)
        ecf_doc.signing_status = "SIGNED"
        ecf_doc.signing_mode = _map_signing_mode(getattr(active_signer, "backend_name", ""))
        ecf_doc.signature_datetime = sig_dt
        ecf_doc.signature_digest_algorithm = SHA256
        ecf_doc.signature_method = RSA_SHA256
        ecf_doc.signature_reference_uri = ""
        ecf_doc.signed_by = actor
        ecf_doc.signing_attempted_at = now
        ecf_doc.signing_completed_at = now
        ecf_doc.xml_unsigned_file.save(
            f"ecf-unsigned-{invoice.official_encf}.xml",
            ContentFile(unsigned_ecf_bytes),
            save=False,
        )
        ecf_doc.xml_signed_file.save(
            submission_filename,
            ContentFile(submission_xml_bytes),
            save=False,
        )
        ecf_doc.printed_representation_file.save(
            f"ecf-ri-{invoice.official_encf}.pdf",
            ContentFile(ri_pdf_bytes),
            save=False,
        )
        ecf_doc.save()

        job: DGIISubmissionJob | None = None
        job_created = False
        if auto_enqueue:
            job, job_created = enqueue_submission_job(
                ecf_document=ecf_doc,
                job_type="SUBMIT_ECF",
                idempotency_key=f"submit:{invoice.official_encf}:{submission_sha256[:16]}",
                max_attempts=max_attempts,
                payload_metadata={
                    "ecf_type": ecf_type,
                    "is_rfce": is_rfce,
                    "dgii_environment": env_name,
                    "security_code": signed_ecf.security_code,
                    "signed_xml_document_id": signed_xml_doc.pk,
                    "signed_rfce_document_id": signed_rfce_doc.pk if signed_rfce_doc else None,
                    "ri_pdf_document_id": ri_pdf_doc.pk,
                },
            )

        record_audit_event(
            actor=actor,
            event_type="dgii_ecf_emission_prepared",
            entity_type="ECFDocument",
            entity_id=ecf_doc.pk,
            message=(
                f"Prepared signed e-CF Tipo {ecf_type} ({invoice.official_encf}) "
                f"for {invoice.internal_code} (rfce={is_rfce}, enqueued={auto_enqueue})"
            ),
            metadata={
                "invoice_internal_code": invoice.internal_code,
                "official_encf": invoice.official_encf,
                "ecf_type": ecf_type,
                "is_rfce": is_rfce,
                "dgii_environment": env_name,
                "security_code": signed_ecf.security_code,
                "certificate_fingerprint": cert_meta.fingerprint_sha256,
                "signed_xml_document_id": signed_xml_doc.pk,
                "signed_rfce_document_id": signed_rfce_doc.pk if signed_rfce_doc else None,
                "ri_pdf_document_id": ri_pdf_doc.pk,
                "submission_job_id": job.pk if job else None,
            },
        )

    return EmissionPipelineResult(
        invoice_internal_code=invoice.internal_code,
        official_encf=invoice.official_encf,
        ecf_type=ecf_type,
        ecf_document=ecf_doc,
        signed_xml_document=signed_xml_doc,
        signed_rfce_document=signed_rfce_doc,
        ri_pdf_document=ri_pdf_doc,
        qr_url=qr_url,
        security_code=signed_ecf.security_code,
        certificate_fingerprint=cert_meta.fingerprint_sha256,
        submission_job=job,
        submission_job_created=job_created,
        is_rfce_flow=is_rfce,
        dgii_environment=env_name,
    )
