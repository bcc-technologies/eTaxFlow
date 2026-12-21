"""Process due DGII submission and TrackId polling jobs from the PostgreSQL queue."""

from __future__ import annotations

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ecf.dgii.services.contracts import DGIIServiceConfiguration
from ecf.dgii.services.http_transport import HttpDGIITransport
from ecf.dgii.services.mock_transport import MockDGIITransport
from ecf.services.submission_queue import claim_next_due_job, process_submission_job
from ecf.signing.backends import get_configured_signer


class Command(BaseCommand):
    help = "Drain due DGII submission / status-polling jobs from the PostgreSQL queue."

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-jobs",
            type=int,
            default=20,
            help="Maximum number of due jobs to process in this run (default: 20).",
        )
        parser.add_argument(
            "--use-mock",
            action="store_true",
            help="Run against MockDGIITransport for offline/local verification.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Emit machine-readable JSON summary.",
        )

    def handle(self, *args, **options):
        max_jobs = max(1, int(options["max_jobs"]))
        use_mock = bool(options["use_mock"])

        signer = get_configured_signer() if getattr(settings, "SIGNING_ENABLED", False) else None
        if use_mock:
            transport = MockDGIITransport()
        else:
            if not getattr(settings, "DGII_LIVE_TRANSPORT_ENABLED", False):
                raise CommandError(
                    "DGII_LIVE_TRANSPORT_ENABLED is false. Pass --use-mock for local tests "
                    "or enable live transport with approved certification settings."
                )
            if signer is None:
                raise CommandError("SIGNING_ENABLED=true is required for live DGII transport.")
            config = DGIIServiceConfiguration(
                environment=settings.DGII_ENVIRONMENT,
                software_name=settings.DGII_SOFTWARE_NAME,
                software_version=settings.DGII_SOFTWARE_VERSION,
                software_type=settings.DGII_SOFTWARE_TYPE,
                url_recepcion=settings.DGII_URL_RECEPCION,
                url_aprobacion_comercial=settings.DGII_URL_APROBACION_COMERCIAL,
                url_autenticacion=settings.DGII_URL_AUTENTICACION,
                live_transport_enabled=True,
            )
            transport = HttpDGIITransport(configuration=config, signer=signer)

        processed = []
        for _ in range(max_jobs):
            job = claim_next_due_job()
            if job is None:
                break
            updated = process_submission_job(job, transport=transport, signer=signer)
            processed.append(
                {
                    "job_id": updated.pk,
                    "job_type": updated.job_type,
                    "status": updated.status,
                    "attempts": updated.attempts,
                    "track_id": updated.track_id,
                    "error_code": updated.last_error_code or None,
                }
            )

        summary = {"processed_count": len(processed), "jobs": processed, "mock": use_mock}
        if options["as_json"]:
            self.stdout.write(json.dumps(summary, indent=2))
        else:
            self.stdout.write(f"Processed {len(processed)} DGII queue job(s).")
