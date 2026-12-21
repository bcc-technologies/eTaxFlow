"""Read-only Django Admin views for NON_PRODUCTION_LAB_ONLY inbound XML models.

Separated from ``ecf/admin.py`` and registered only when
``settings.ETAXFLOW_ENABLE_LAB_ADMIN`` is True (default: True in DEBUG,
False in staging/production).
"""

from __future__ import annotations

from django.contrib import admin

from .models import (
    InboundXMLLabAuditEvent,
    InboundXMLLabRecord,
    InboundXMLLabWorkflowEvent,
)


class InboundXMLLabRecordAdmin(admin.ModelAdmin):
    """Read-only lab records. No submit/approve/TrackId actions."""

    list_display = (
        "filename",
        "document_type",
        "raw_sha256",
        "signature_present",
        "local_xsd_valid",
        "lab_mode",
        "compliance_status",
        "created_at",
    )
    list_per_page = 50
    search_fields = ("raw_sha256", "filename", "document_type")
    list_filter = ("document_type", "signature_present", "local_xsd_valid", "lab_mode")
    readonly_fields = (
        "created_at",
        "updated_at",
        "source_path",
        "filename",
        "raw_sha256",
        "raw_size_bytes",
        "root_tag",
        "document_type",
        "classification_status",
        "signature_present",
        "signature_verification_status",
        "signature_verified",
        "production_signature_ready",
        "schema_validation_scope",
        "xsd_path",
        "xsd_available",
        "xsd_compiled",
        "local_xsd_valid",
        "xsd_error_count",
        "errors_json",
        "persisted_raw_xml",
        "raw_xml_text",
        "compliance_status",
        "dgii_submission_allowed",
        "certification_evidence",
        "track_id",
        "dgii_call_made",
        "lab_mode",
    )
    fieldsets = (
        (
            "NON_PRODUCTION_LAB_ONLY — not a fiscal document, not DGII evidence",
            {
                "description": (
                    "These rows are synthetic inbound lab analysis only. "
                    "They are not received e-CF documents. No submit, approve, "
                    "certify, or TrackId actions exist."
                ),
                "fields": (
                    "lab_mode",
                    "compliance_status",
                    "dgii_submission_allowed",
                    "certification_evidence",
                    "track_id",
                    "dgii_call_made",
                    "filename",
                    "source_path",
                    "raw_sha256",
                    "raw_size_bytes",
                    "root_tag",
                    "document_type",
                    "classification_status",
                    "signature_present",
                    "signature_verification_status",
                    "signature_verified",
                    "production_signature_ready",
                    "schema_validation_scope",
                    "xsd_path",
                    "xsd_available",
                    "xsd_compiled",
                    "local_xsd_valid",
                    "xsd_error_count",
                    "errors_json",
                    "persisted_raw_xml",
                    "raw_xml_text",
                    "created_at",
                    "updated_at",
                ),
            },
        ),
    )
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class InboundXMLLabWorkflowEventAdmin(admin.ModelAdmin):
    """Read-only lab workflow events. No submit/approve/TrackId actions."""

    list_display = (
        "id",
        "lab_record",
        "route",
        "status",
        "reason",
        "lab_mode",
        "compliance_status",
        "created_at",
    )
    list_select_related = ("lab_record",)
    list_per_page = 50
    search_fields = ("route", "status", "lab_record__raw_sha256", "lab_record__filename")
    list_filter = ("route", "status", "lab_mode")
    readonly_fields = (
        "created_at",
        "updated_at",
        "lab_record",
        "route",
        "status",
        "reason",
        "rule_version",
        "input_summary_json",
        "output_summary_json",
        "compliance_status",
        "dgii_submission_allowed",
        "certification_evidence",
        "track_id",
        "dgii_call_made",
        "lab_mode",
    )
    fieldsets = (
        (
            "NON_PRODUCTION_LAB_ONLY — not fiscal acceptance, not DGII evidence",
            {
                "description": (
                    "Lab workflow routing events only. No submit, approve, certify, "
                    "send, sign, or TrackId actions exist."
                ),
                "fields": (
                    "lab_mode",
                    "compliance_status",
                    "dgii_submission_allowed",
                    "certification_evidence",
                    "track_id",
                    "dgii_call_made",
                    "lab_record",
                    "route",
                    "status",
                    "reason",
                    "rule_version",
                    "input_summary_json",
                    "output_summary_json",
                    "created_at",
                    "updated_at",
                ),
            },
        ),
    )
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class InboundXMLLabAuditEventAdmin(admin.ModelAdmin):
    """Read-only lab audit events. No submit/approve/delete/purge/TrackId actions."""

    list_display = (
        "id",
        "lab_record",
        "event_type",
        "retention_decision",
        "severity",
        "lab_mode",
        "compliance_status",
        "created_at",
    )
    list_select_related = ("lab_record", "workflow_event")
    list_per_page = 50
    search_fields = (
        "event_type",
        "retention_decision",
        "severity",
        "lab_record__raw_sha256",
        "lab_record__filename",
    )
    list_filter = ("event_type", "retention_decision", "severity", "lab_mode")
    readonly_fields = (
        "created_at",
        "updated_at",
        "lab_record",
        "workflow_event",
        "event_type",
        "retention_decision",
        "severity",
        "reason",
        "policy_version",
        "input_summary_json",
        "output_summary_json",
        "compliance_status",
        "dgii_submission_allowed",
        "certification_evidence",
        "track_id",
        "dgii_call_made",
        "lab_mode",
    )
    fieldsets = (
        (
            "NON_PRODUCTION_LAB_ONLY — not DGII audit trail, not legal retention",
            {
                "description": (
                    "Lab audit/retention events only. No submit, approve, certify, "
                    "send, sign, delete, purge, or TrackId actions exist."
                ),
                "fields": (
                    "lab_mode",
                    "compliance_status",
                    "dgii_submission_allowed",
                    "certification_evidence",
                    "track_id",
                    "dgii_call_made",
                    "lab_record",
                    "workflow_event",
                    "event_type",
                    "retention_decision",
                    "severity",
                    "reason",
                    "policy_version",
                    "input_summary_json",
                    "output_summary_json",
                    "created_at",
                    "updated_at",
                ),
            },
        ),
    )
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


def register_lab_admins() -> None:
    """Register read-only lab models in Django Admin if not already registered."""
    registrations = (
        (InboundXMLLabRecord, InboundXMLLabRecordAdmin),
        (InboundXMLLabWorkflowEvent, InboundXMLLabWorkflowEventAdmin),
        (InboundXMLLabAuditEvent, InboundXMLLabAuditEventAdmin),
    )
    for model, admin_cls in registrations:
        if not admin.site.is_registered(model):
            admin.site.register(model, admin_cls)
