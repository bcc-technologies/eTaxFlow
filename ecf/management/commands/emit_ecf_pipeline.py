"""Management command to run the controlled e-CF emission pipeline for an invoice.

Fails closed when signing is disabled unless an approved signer is configured.
"""

from __future__ import annotations

import json
from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from ecf.dgii.xml_messages import ECFReferenceInfo
from ecf.services.emission_pipeline import prepare_and_enqueue_ecf_emission
from ecf.signing import EphemeralTestSignerBackend, SignerError
from invoicing.models import Invoice


class Command(BaseCommand):
    help = "Validate, build, sign, vault (XML + QR RI PDF), and enqueue an e-CF invoice."

    def add_arguments(self, parser):
        parser.add_argument(
            "--internal-code",
            required=True,
            help="Invoice internal_code to emit.",
        )
        parser.add_argument(
            "--environment",
            default=None,
            help="DGII environment label (defaults to settings.DGII_ENVIRONMENT).",
        )
        parser.add_argument(
            "--allow-demo-encf",
            action="store_true",
            help="Allow demo/unauthorized eNCF for non-production testing.",
        )
        parser.add_argument(
            "--no-enqueue",
            action="store_true",
            help="Generate, sign, and vault artifacts without enqueuing a DGIISubmissionJob.",
        )
        parser.add_argument(
            "--ephemeral-test-signer",
            action="store_true",
            help="Use EphemeralTestSignerBackend (requires SIGNING_ALLOW_TEST_ONLY=true and --allow-demo-encf).",
        )
        parser.add_argument("--ncf-modificado", default="")
        parser.add_argument("--fecha-ncf-modificado", default="")
        parser.add_argument("--codigo-modificacion", default="")
        parser.add_argument("--razon-modificacion", default="")
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Emit machine-readable JSON summary.",
        )

    def handle(self, *args, **options):
        internal_code = options["internal_code"].strip()
        try:
            invoice = Invoice.objects.select_related(
                "issuer",
                "customer",
                "fiscal_document_type_ref",
                "income_type",
                "payment_type",
            ).get(internal_code=internal_code)
        except Invoice.DoesNotExist as exc:
            raise CommandError(f"Invoice {internal_code!r} not found.") from exc

        reference = None
        if options["ncf_modificado"] or options["fecha_ncf_modificado"] or options["codigo_modificacion"]:
            try:
                fecha_mod = date.fromisoformat(options["fecha_ncf_modificado"].strip())
            except ValueError as exc:
                raise CommandError("--fecha-ncf-modificado must be YYYY-MM-DD.") from exc
            reference = ECFReferenceInfo(
                ncf_modificado=options["ncf_modificado"].strip(),
                fecha_ncf_modificado=fecha_mod,
                codigo_modificacion=options["codigo_modificacion"].strip(),
                razon_modificacion=options["razon_modificacion"].strip(),
            )

        signer = None
        if options["ephemeral_test_signer"]:
            if not options["allow_demo_encf"] or not getattr(settings, "SIGNING_ALLOW_TEST_ONLY", False):
                raise CommandError(
                    "--ephemeral-test-signer requires BOTH --allow-demo-encf and SIGNING_ALLOW_TEST_ONLY=true."
                )
            signer = EphemeralTestSignerBackend()

        try:
            result = prepare_and_enqueue_ecf_emission(
                invoice,
                reference=reference,
                dgii_environment=options["environment"],
                signer=signer,
                allow_demo_encf=options["allow_demo_encf"],
                auto_enqueue=not options["no_enqueue"],
            )
        except (ValidationError, SignerError) as exc:
            raise CommandError(str(exc)) from exc

        payload = {
            "invoice_internal_code": result.invoice_internal_code,
            "official_encf": result.official_encf,
            "ecf_type": result.ecf_type,
            "is_rfce_flow": result.is_rfce_flow,
            "dgii_environment": result.dgii_environment,
            "security_code": result.security_code,
            "certificate_fingerprint": result.certificate_fingerprint,
            "ecf_document_id": result.ecf_document.pk,
            "signed_xml_document_id": result.signed_xml_document.pk,
            "signed_rfce_document_id": result.signed_rfce_document.pk if result.signed_rfce_document else None,
            "ri_pdf_document_id": result.ri_pdf_document.pk,
            "submission_job_id": result.submission_job.pk if result.submission_job else None,
            "submission_job_created": result.submission_job_created,
        }
        if options["as_json"]:
            self.stdout.write(json.dumps(payload, indent=2))
        else:
            self.stdout.write(
                f"Prepared e-CF {result.official_encf} (Tipo {result.ecf_type}, "
                f"RFCE={result.is_rfce_flow}, CodigoSeguridad={result.security_code}, "
                f"Job={payload['submission_job_id']})"
            )
