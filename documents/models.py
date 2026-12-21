import hashlib
from django.conf import settings
from django.db import models, transaction

from audit.services import record_audit_event


class Document(models.Model):
    DOCUMENT_DIRECTIONS = [
        ("INBOUND", "Inbound"),
        ("OUTBOUND", "Outbound"),
        ("INTERNAL", "Internal"),
    ]
    DOCUMENT_KINDS = [
        ("INVOICE", "Invoice"),
        ("QUOTATION", "Quotation"),
        ("CREDIT_NOTE", "Credit Note"),
        ("DEBIT_NOTE", "Debit Note"),
        ("RECEIPT", "Receipt"),
        ("CONTRACT", "Contract"),
        ("XML", "XML"),
        ("PDF", "PDF"),
        ("IMAGE", "Image"),
        ("OTHER", "Other"),
    ]
    SOURCES = [
        ("MANUAL_UPLOAD", "Manual Upload"),
        ("GENERATED", "Generated"),
        ("EMAIL", "Email"),
        ("API", "API"),
        ("LEGACY_IMPORT", "Legacy Import"),
    ]
    STATUSES = [
        ("DRAFT", "Draft"),
        ("STORED", "Stored"),
        ("LINKED", "Linked"),
        ("ARCHIVED", "Archived"),
        ("VOIDED", "Voided"),
    ]

    internal_code = models.CharField(max_length=50, unique=True)
    document_direction = models.CharField(max_length=20, choices=DOCUMENT_DIRECTIONS)
    document_kind = models.CharField(max_length=20, choices=DOCUMENT_KINDS)
    source = models.CharField(max_length=20, choices=SOURCES)
    original_filename = models.CharField(max_length=255)
    file = models.FileField(upload_to="documents/%Y/%m/%d")
    mime_type = models.CharField(max_length=100, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    sha256_hash = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default="DRAFT")
    issuer = models.ForeignKey("organizations.Organization", null=True, blank=True, on_delete=models.SET_NULL, related_name="documents")
    related_contact = models.ForeignKey("contacts.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="documents")
    related_invoice = models.ForeignKey(
        "invoicing.Invoice",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="documents",
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["sha256_hash"], name="doc_sha256_idx"),
            models.Index(
                fields=["related_invoice", "document_kind", "source", "sha256_hash"],
                name="doc_inv_kind_src_sha_idx",
            ),
            models.Index(fields=["status", "created_at"], name="doc_status_created_idx"),
        ]

    def _compute_file_metadata(self, file_obj) -> None:
        self.file_size = file_obj.size
        hasher = hashlib.sha256()
        file_obj.open("rb")
        try:
            if hasattr(file_obj, "chunks"):
                for chunk in file_obj.chunks():
                    hasher.update(chunk)
            else:
                while chunk := file_obj.read(65536):
                    hasher.update(chunk)
            file_obj.seek(0)
        finally:
            if getattr(file_obj, "_committed", True):
                file_obj.close()
        self.sha256_hash = hasher.hexdigest()
        if not self.mime_type:
            self.mime_type = getattr(file_obj, "content_type", None) or "application/octet-stream"

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        previous_invoice_id = None
        previous_file_name = None
        if not is_new:
            previous = (
                Document.objects.only("related_invoice_id", "file")
                .filter(pk=self.pk)
                .first()
            )
            if previous is not None:
                previous_invoice_id = previous.related_invoice_id
                previous_file_name = previous.file.name

        file_obj = self.file
        if file_obj:
            file_changed = (
                is_new
                or not self.sha256_hash
                or not getattr(file_obj, "_committed", True)
                or file_obj.name != previous_file_name
            )
            if file_changed:
                self._compute_file_metadata(file_obj)

        with transaction.atomic():
            super().save(*args, **kwargs)

            if is_new:
                record_audit_event(
                    actor=self.created_by,
                    event_type="document_uploaded",
                    entity_type="Document",
                    entity_id=self.pk,
                    message="Document uploaded and stored",
                    metadata={"filename": self.original_filename, "sha256": self.sha256_hash},
                )

            if self.related_invoice_id and self.related_invoice_id != previous_invoice_id:
                record_audit_event(
                    actor=self.created_by,
                    event_type="document_linked_to_invoice",
                    entity_type="Document",
                    entity_id=self.pk,
                    message=f"Document linked to invoice {self.related_invoice.internal_code}",
                    metadata={
                        "related_invoice": self.related_invoice.internal_code,
                        "invoice_id": self.related_invoice.pk,
                    },
                )

    def __str__(self):
        return self.internal_code
