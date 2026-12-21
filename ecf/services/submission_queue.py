"""PostgreSQL-backed asynchronous submission, TrackId polling, and contingency queue.

Uses ``select_for_update(skip_locked=True)`` so multiple workers can drain jobs
safely without Redis or external broker infrastructure.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db import models, transaction
from django.utils import timezone

from audit.services import record_audit_event
from ecf.dgii.services.contracts import (
    DGIIServiceTransport,
    ReceptionRequest,
)
from ecf.dgii.services.http_transport import DGIITransportError
from ecf.models import DGIISubmissionJob, ECFDocument
from ecf.signing.base import SignerBackend, SignerError

TERMINAL_DGII_STATUSES = frozenset({"ACCEPTED", "ACCEPTED_CONDITIONAL", "REJECTED"})


def enqueue_submission_job(
    *,
    ecf_document: ECFDocument,
    job_type: str,
    idempotency_key: str,
    max_attempts: int = 5,
    delay_seconds: int = 0,
    track_id: str | None = None,
    payload_metadata: dict[str, Any] | None = None,
) -> tuple[DGIISubmissionJob, bool]:
    """Idempotently enqueue a DGII job onto the PostgreSQL queue."""
    next_at = timezone.now() + timedelta(seconds=max(0, delay_seconds))
    job, created = DGIISubmissionJob.objects.get_or_create(
        idempotency_key=idempotency_key,
        defaults={
            "ecf_document": ecf_document,
            "job_type": job_type,
            "status": "PENDING",
            "max_attempts": max_attempts,
            "next_attempt_at": next_at,
            "track_id": track_id,
            "payload_metadata": payload_metadata or {},
        },
    )
    return job, created


def claim_next_due_job() -> DGIISubmissionJob | None:
    """Atomically claim the next due PENDING or RETRY_SCHEDULED job."""
    now = timezone.now()
    with transaction.atomic():
        job = (
            DGIISubmissionJob.objects.select_for_update(skip_locked=True)
            .select_related("ecf_document", "ecf_document__invoice")
            .filter(status__in=["PENDING", "RETRY_SCHEDULED"])
            .filter(
                models.Q(next_attempt_at__isnull=True) | models.Q(next_attempt_at__lte=now)
            )
            .order_by("next_attempt_at", "created_at")
            .first()
        )
        if job is None:
            return None
        job.status = "IN_PROGRESS"
        job.attempts += 1
        job.save(update_fields=["status", "attempts", "updated_at"])
        return job


def _schedule_retry_or_contingency(
    job: DGIISubmissionJob,
    *,
    error_code: str,
    error_message: str,
    retryable: bool,
    base_backoff_seconds: int,
) -> DGIISubmissionJob:
    job.last_error_code = error_code[:64]
    job.last_error_message = error_message[:500]
    if not retryable:
        job.status = "FAILED"
        job.next_attempt_at = None
    elif job.attempts >= job.max_attempts:
        job.status = "CONTINGENCY_HOLD"
        job.next_attempt_at = None
    else:
        backoff = base_backoff_seconds * (2 ** max(0, job.attempts - 1))
        job.status = "RETRY_SCHEDULED"
        job.next_attempt_at = timezone.now() + timedelta(seconds=backoff)

    job.save(
        update_fields=[
            "status",
            "next_attempt_at",
            "last_error_code",
            "last_error_message",
            "updated_at",
        ]
    )
    record_audit_event(
        event_type="dgii_job_error",
        entity_type="DGIISubmissionJob",
        entity_id=job.pk,
        message=f"DGII job {job.job_type} transitioned to {job.status}: {job.last_error_code}",
        metadata={
            "job_type": job.job_type,
            "status": job.status,
            "attempts": job.attempts,
            "max_attempts": job.max_attempts,
            "error_code": job.last_error_code,
        },
    )
    return job


def process_submission_job(
    job: DGIISubmissionJob,
    *,
    transport: DGIIServiceTransport,
    signer: SignerBackend | None = None,
    base_backoff_seconds: int = 60,
) -> DGIISubmissionJob:
    """Execute a claimed DGII submission or status-polling job with retry & contingency."""
    ecf = job.ecf_document
    invoice = ecf.invoice

    try:
        if job.job_type == "SUBMIT_ECF":
            if ecf.xml_signed_file:
                with ecf.xml_signed_file.open("rb") as fh:
                    xml_bytes = fh.read()
            elif ecf.xml_unsigned_file and signer is not None:
                with ecf.xml_unsigned_file.open("rb") as fh:
                    unsigned_bytes = fh.read()
                signed_res = signer.sign_xml(unsigned_bytes)
                xml_bytes = signed_res.signed_xml_bytes
            else:
                return _schedule_retry_or_contingency(
                    job,
                    error_code="MISSING_SIGNED_XML",
                    error_message="ECFDocument lacks xml_signed_file (or unsigned file + signer).",
                    retryable=False,
                    base_backoff_seconds=base_backoff_seconds,
                )

            result = transport.submit_reception(
                ReceptionRequest(
                    xml_bytes=xml_bytes,
                    invoice_internal_code=invoice.internal_code,
                    ecf_type=ecf.ecf_type or "31",
                )
            )
            now = timezone.now()
            with transaction.atomic():
                ecf.dgii_track_id = result.track_id
                ecf.dgii_status = "SENT" if result.status not in TERMINAL_DGII_STATUSES else result.status
                ecf.dgii_status_message = result.message
                ecf.submitted_at = now
                ecf.save(
                    update_fields=[
                        "dgii_track_id",
                        "dgii_status",
                        "dgii_status_message",
                        "submitted_at",
                        "updated_at",
                    ]
                )
                job.status = "SUCCEEDED"
                job.track_id = result.track_id
                job.next_attempt_at = None
                job.last_error_code = ""
                job.last_error_message = ""
                job.save(
                    update_fields=[
                        "status",
                        "track_id",
                        "next_attempt_at",
                        "last_error_code",
                        "last_error_message",
                        "updated_at",
                    ]
                )
                enqueue_submission_job(
                    ecf_document=ecf,
                    job_type="POLL_STATUS",
                    idempotency_key=f"poll:{ecf.pk}:{result.track_id}",
                    track_id=result.track_id,
                    delay_seconds=15,
                )
                record_audit_event(
                    event_type="dgii_ecf_submitted",
                    entity_type="ECFDocument",
                    entity_id=ecf.pk,
                    message=f"Submitted {invoice.internal_code} (mock={result.mock})",
                    metadata={
                        "track_id": result.track_id,
                        "status": result.status,
                        "mock": result.mock,
                    },
                )
            return job

        if job.job_type == "POLL_STATUS":
            track_id = (job.track_id or ecf.dgii_track_id or "").strip()
            if not track_id:
                return _schedule_retry_or_contingency(
                    job,
                    error_code="MISSING_TRACK_ID",
                    error_message="Cannot poll status without a track_id.",
                    retryable=False,
                    base_backoff_seconds=base_backoff_seconds,
                )

            status_res = transport.consult_status(track_id)
            now = timezone.now()
            ecf.dgii_status = (
                status_res.status
                if status_res.status in {c[0] for c in ECFDocument.DGII_STATUSES}
                else "IN_PROCESS"
            )
            ecf.dgii_status_message = status_res.status_message
            ecf.last_status_check_at = now
            ecf.save(
                update_fields=[
                    "dgii_status",
                    "dgii_status_message",
                    "last_status_check_at",
                    "updated_at",
                ]
            )

            if ecf.dgii_status in TERMINAL_DGII_STATUSES:
                job.status = "SUCCEEDED"
                job.next_attempt_at = None
                job.save(update_fields=["status", "next_attempt_at", "updated_at"])
                record_audit_event(
                    event_type="dgii_status_terminal",
                    entity_type="ECFDocument",
                    entity_id=ecf.pk,
                    message=f"DGII terminal status {ecf.dgii_status} for track_id={track_id}",
                    metadata={
                        "track_id": track_id,
                        "dgii_status": ecf.dgii_status,
                        "mock": status_res.mock,
                    },
                )
                return job

            return _schedule_retry_or_contingency(
                job,
                error_code="DGII_STILL_IN_PROCESS",
                error_message=status_res.status_message or "DGII status still in process.",
                retryable=True,
                base_backoff_seconds=base_backoff_seconds,
            )

        return _schedule_retry_or_contingency(
            job,
            error_code="UNSUPPORTED_JOB_TYPE",
            error_message=f"Unsupported job_type={job.job_type!r}.",
            retryable=False,
            base_backoff_seconds=base_backoff_seconds,
        )

    except DGIITransportError as exc:
        return _schedule_retry_or_contingency(
            job,
            error_code=exc.code,
            error_message=str(exc),
            retryable=exc.retryable,
            base_backoff_seconds=base_backoff_seconds,
        )
    except SignerError as exc:
        return _schedule_retry_or_contingency(
            job,
            error_code="SIGNER_ERROR",
            error_message=str(exc),
            retryable=False,
            base_backoff_seconds=base_backoff_seconds,
        )
