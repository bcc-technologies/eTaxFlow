from django.conf import settings
from django.db import models


class ECFDocument(models.Model):
    ENVIRONMENTS = [
        ("DEV", "Development"),
        ("PRE_CERTIFICATION", "Pre-certification"),
        ("CERTIFICATION", "Certification"),
        ("PRODUCTION", "Production"),
    ]
    DGII_STATUSES = [
        ("NOT_SENT", "Not Sent"),
        ("SENT", "Sent"),
        ("IN_PROCESS", "In Process"),
        ("ACCEPTED", "Accepted"),
        ("ACCEPTED_CONDITIONAL", "Accepted Conditional"),
        ("REJECTED", "Rejected"),
        ("ERROR", "Error"),
    ]
    SIGNING_STATUSES = [
        ("UNSIGNED", "Unsigned"),
        ("SIGNING_PLACEHOLDER", "Signing placeholder only"),
        ("SIGNING_READY", "Signing ready (future)"),
        ("SIGNED", "Signed (reserved — not implemented)"),
        ("SIGNING_FAILED", "Signing failed"),
    ]
    SIGNING_MODES = [
        ("NONE", "None"),
        ("PLACEHOLDER_ONLY", "Placeholder only (non-production)"),
        ("EXTERNAL_FUTURE_SERVICE", "External future service"),
    ]

    invoice = models.OneToOneField("invoicing.Invoice", on_delete=models.CASCADE, related_name="ecf_document")
    environment = models.CharField(max_length=30, choices=ENVIRONMENTS, default="DEV")
    ecf_type = models.CharField(max_length=100, blank=True)
    xml_unsigned_file = models.FileField(upload_to="ecf/unsigned/%Y/%m/%d", null=True, blank=True)
    xml_signed_file = models.FileField(upload_to="ecf/signed/%Y/%m/%d", null=True, blank=True)
    printed_representation_file = models.FileField(upload_to="ecf/printed/%Y/%m/%d", null=True, blank=True)
    dgii_track_id = models.CharField(max_length=255, null=True, blank=True)
    dgii_status = models.CharField(max_length=30, choices=DGII_STATUSES, default="NOT_SENT")
    dgii_status_message = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    last_status_check_at = models.DateTimeField(null=True, blank=True)

    # Signing placeholder / readiness (NOT real digital signing).
    signing_status = models.CharField(
        max_length=30,
        choices=SIGNING_STATUSES,
        default="UNSIGNED",
    )
    signing_mode = models.CharField(
        max_length=40,
        choices=SIGNING_MODES,
        default="NONE",
    )
    signature_datetime = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Placeholder FechaHoraFirma only; not a real digital signature timestamp.",
    )
    signature_digest_algorithm = models.CharField(max_length=64, null=True, blank=True)
    signature_method = models.CharField(max_length=128, null=True, blank=True)
    signature_reference_uri = models.CharField(max_length=255, null=True, blank=True)
    signature_placeholder_note = models.TextField(blank=True)
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ecf_signing_placeholder_actions",
    )
    signing_attempted_at = models.DateTimeField(null=True, blank=True)
    signing_completed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"ECF for {self.invoice.internal_code}"

    @property
    def has_real_signed_artifact(self) -> bool:
        """True only when a signed XML file exists — never set by placeholder flow."""
        return bool(self.xml_signed_file)


class DGIISubmissionJob(models.Model):
    """PostgreSQL-backed async queue for DGII submissions, TrackId polling, and contingency."""

    JOB_TYPES = [
        ("SUBMIT_ECF", "Submit e-CF"),
        ("POLL_STATUS", "Poll TrackId Status"),
        ("SUBMIT_ACECF", "Submit Commercial Approval (ACECF)"),
        ("SUBMIT_ARECF", "Submit Receipt Acknowledgment (ARECF)"),
    ]
    STATUSES = [
        ("PENDING", "Pending"),
        ("IN_PROGRESS", "In Progress"),
        ("RETRY_SCHEDULED", "Retry Scheduled"),
        ("CONTINGENCY_HOLD", "Contingency Hold"),
        ("SUCCEEDED", "Succeeded"),
        ("FAILED", "Failed"),
    ]

    ecf_document = models.ForeignKey(
        ECFDocument,
        on_delete=models.CASCADE,
        related_name="submission_jobs",
    )
    job_type = models.CharField(max_length=32, choices=JOB_TYPES)
    status = models.CharField(max_length=32, choices=STATUSES, default="PENDING")
    idempotency_key = models.CharField(max_length=128, unique=True)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=5)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    track_id = models.CharField(max_length=255, null=True, blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    last_error_message = models.TextField(blank=True)
    payload_metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["next_attempt_at", "created_at"]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="dgii_job_due_idx"),
            models.Index(fields=["ecf_document", "job_type"], name="dgii_job_ecf_type_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.job_type} [{self.status}] ({self.idempotency_key})"


class InboundXMLLabRecord(models.Model):
    """NON_PRODUCTION_LAB_ONLY analysis row. Not a fiscal document. Not DGII evidence."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    source_path = models.CharField(max_length=512, blank=True)
    filename = models.CharField(max_length=255, blank=True)
    raw_sha256 = models.CharField(max_length=64, unique=True, db_index=True)
    raw_size_bytes = models.PositiveIntegerField(default=0)
    root_tag = models.CharField(max_length=64, blank=True, db_index=True)
    document_type = models.CharField(max_length=32, db_index=True)
    classification_status = models.CharField(max_length=64, blank=True)
    signature_present = models.BooleanField(default=False)
    signature_verification_status = models.CharField(max_length=64, blank=True)
    signature_verified = models.BooleanField(default=False)
    production_signature_ready = models.BooleanField(default=False)
    schema_validation_scope = models.CharField(max_length=64, blank=True)
    xsd_path = models.CharField(max_length=512, blank=True)
    xsd_available = models.BooleanField(default=False)
    xsd_compiled = models.BooleanField(default=False)
    local_xsd_valid = models.BooleanField(null=True, blank=True)
    xsd_error_count = models.PositiveIntegerField(default=0)
    errors_json = models.JSONField(default=list)
    persisted_raw_xml = models.BooleanField(default=False)
    raw_xml_text = models.TextField(blank=True, default="")
    compliance_status = models.CharField(max_length=32, default="NOT_DGII_COMPLIANT")
    dgii_submission_allowed = models.BooleanField(default=False)
    certification_evidence = models.BooleanField(default=False)
    track_id = models.CharField(max_length=255, null=True, blank=True, default=None)
    dgii_call_made = models.BooleanField(default=False)
    lab_mode = models.CharField(max_length=40, default="NON_PRODUCTION_LAB_ONLY")

    class Meta:
        verbose_name = "Inbound XML lab record (NON_PRODUCTION_LAB_ONLY)"
        verbose_name_plural = "Inbound XML lab records (NON_PRODUCTION_LAB_ONLY)"
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["document_type", "root_tag"]),
        ]

    def __str__(self) -> str:
        return f"Lab {self.document_type} {self.filename or self.raw_sha256[:12]}"


class InboundXMLLabWorkflowEvent(models.Model):
    """NON_PRODUCTION_LAB_ONLY workflow routing event. Not fiscal acceptance."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    lab_record = models.ForeignKey(
        InboundXMLLabRecord,
        on_delete=models.CASCADE,
        related_name="lab_workflow_events",
    )
    route = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=32, db_index=True)
    reason = models.CharField(max_length=128, blank=True)
    rule_version = models.CharField(max_length=32, default="phase-032-v1")
    input_summary_json = models.JSONField(default=dict)
    output_summary_json = models.JSONField(default=dict)
    compliance_status = models.CharField(max_length=32, default="NOT_DGII_COMPLIANT")
    dgii_submission_allowed = models.BooleanField(default=False)
    certification_evidence = models.BooleanField(default=False)
    track_id = models.CharField(max_length=255, null=True, blank=True, default=None)
    dgii_call_made = models.BooleanField(default=False)
    lab_mode = models.CharField(max_length=40, default="NON_PRODUCTION_LAB_ONLY")

    class Meta:
        verbose_name = "Inbound XML lab workflow event (NON_PRODUCTION_LAB_ONLY)"
        verbose_name_plural = "Inbound XML lab workflow events (NON_PRODUCTION_LAB_ONLY)"
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["route", "status"]),
            models.Index(fields=["lab_record", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"LabWorkflow {self.route} record={self.lab_record_id}"


class InboundXMLLabAuditEvent(models.Model):
    """NON_PRODUCTION_LAB_ONLY audit/retention event. Not a DGII audit trail."""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    lab_record = models.ForeignKey(
        InboundXMLLabRecord,
        on_delete=models.CASCADE,
        related_name="lab_audit_events",
        null=True,
        blank=True,
    )
    workflow_event = models.ForeignKey(
        InboundXMLLabWorkflowEvent,
        on_delete=models.CASCADE,
        related_name="lab_audit_events",
        null=True,
        blank=True,
    )
    event_type = models.CharField(max_length=64, db_index=True)
    retention_decision = models.CharField(max_length=64, blank=True, db_index=True)
    severity = models.CharField(max_length=16, default="INFO", db_index=True)
    reason = models.CharField(max_length=128, blank=True)
    policy_version = models.CharField(max_length=32, default="phase-033-v1")
    input_summary_json = models.JSONField(default=dict)
    output_summary_json = models.JSONField(default=dict)
    compliance_status = models.CharField(max_length=32, default="NOT_DGII_COMPLIANT")
    dgii_submission_allowed = models.BooleanField(default=False)
    certification_evidence = models.BooleanField(default=False)
    track_id = models.CharField(max_length=255, null=True, blank=True, default=None)
    dgii_call_made = models.BooleanField(default=False)
    lab_mode = models.CharField(max_length=40, default="NON_PRODUCTION_LAB_ONLY")

    class Meta:
        verbose_name = "Inbound XML lab audit event (NON_PRODUCTION_LAB_ONLY)"
        verbose_name_plural = "Inbound XML lab audit events (NON_PRODUCTION_LAB_ONLY)"
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["event_type", "retention_decision"]),
            models.Index(fields=["lab_record", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"LabAudit {self.event_type} record={self.lab_record_id}"
