from django.conf import settings
from django.contrib import admin

from invoicing.admin import InvoiceAdmin

from .admin_actions import ECF_INVOICE_ADMIN_ACTIONS
from .models import DGIISubmissionJob, ECFDocument

# Attach e-CF / e-NCF actions to InvoiceAdmin from the ecf layer (keeps invoicing acyclic).
InvoiceAdmin.register_extension_actions(ECF_INVOICE_ADMIN_ACTIONS)


@admin.register(ECFDocument)
class ECFDocumentAdmin(admin.ModelAdmin):
    list_display = (
        "invoice",
        "environment",
        "signing_status",
        "signing_mode",
        "signature_datetime",
        "signing_attempted_at",
        "signing_completed_at",
        "dgii_status",
        "dgii_track_id",
        "created_at",
    )
    list_select_related = ("invoice", "signed_by")
    list_per_page = 50
    search_fields = ("invoice__internal_code", "dgii_track_id")
    list_filter = ("environment", "signing_status", "signing_mode", "dgii_status")
    readonly_fields = (
        "signing_status",
        "signing_mode",
        "signature_datetime",
        "signature_digest_algorithm",
        "signature_method",
        "signature_reference_uri",
        "signature_placeholder_note",
        "signed_by",
        "signing_attempted_at",
        "signing_completed_at",
        "created_at",
        "updated_at",
    )
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "invoice",
                    "environment",
                    "ecf_type",
                    "xml_unsigned_file",
                    "xml_signed_file",
                    "printed_representation_file",
                    "dgii_track_id",
                    "dgii_status",
                    "dgii_status_message",
                    "submitted_at",
                    "last_status_check_at",
                )
            },
        ),
        (
            "Signing placeholder (NOT real digital signing)",
            {
                "fields": (
                    "signing_status",
                    "signing_mode",
                    "signature_datetime",
                    "signature_digest_algorithm",
                    "signature_method",
                    "signature_reference_uri",
                    "signature_placeholder_note",
                    "signed_by",
                    "signing_attempted_at",
                    "signing_completed_at",
                    "created_at",
                    "updated_at",
                ),
                "description": (
                    "FechaHoraFirma may be represented via signature_datetime as a local "
                    "placeholder only. Real XMLDSig, certificates, and private keys are not "
                    "implemented. Signature remains missing until a future signing phase."
                ),
            },
        ),
    )


@admin.register(DGIISubmissionJob)
class DGIISubmissionJobAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "ecf_document",
        "job_type",
        "status",
        "attempts",
        "max_attempts",
        "track_id",
        "next_attempt_at",
        "updated_at",
    )
    list_select_related = ("ecf_document", "ecf_document__invoice")
    list_per_page = 50
    list_filter = ("job_type", "status")
    search_fields = ("idempotency_key", "track_id", "ecf_document__invoice__internal_code")
    readonly_fields = (
        "idempotency_key",
        "attempts",
        "track_id",
        "last_error_code",
        "last_error_message",
        "created_at",
        "updated_at",
    )


if getattr(settings, "ETAXFLOW_ENABLE_LAB_ADMIN", False):
    from .lab_admin import register_lab_admins

    register_lab_admins()
