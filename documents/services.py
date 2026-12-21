"""Document vault domain services.

Centralizes transactional, row-locked, SHA-256-idempotent persistence for
generated invoice artifacts (XML drafts, previews, printed PDFs) without
introducing a reverse import dependency on ``invoicing`` or ``ecf``.
"""

from __future__ import annotations

import hashlib
from typing import Any, Callable

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction

from audit.services import record_audit_event
from documents.models import Document


def store_generated_invoice_document(
    *,
    invoice,
    payload_bytes: bytes,
    filename: str,
    internal_code_prefix: str,
    document_kind: str,
    mime_type: str,
    audit_event_type: str,
    audit_message: str,
    audit_metadata_builder: Callable[[Document], dict[str, Any]],
    created_by=None,
    match_original_filename: bool = True,
) -> tuple[Document, bool]:
    """Persist or reuse a SHA-256-identical generated Document for an invoice.

    Locks the parent invoice row inside ``transaction.atomic()`` to prevent
    concurrent version-number / ``internal_code`` races across workers.
    """
    if invoice is None:
        raise ValidationError("Invoice must be provided.")

    sha256_hash = hashlib.sha256(payload_bytes).hexdigest()

    with transaction.atomic():
        # Lock parent invoice row without importing invoicing.models (preserves DAG).
        invoice.__class__.objects.select_for_update().get(pk=invoice.pk)

        lookup: dict[str, Any] = {
            "related_invoice": invoice,
            "document_kind": document_kind,
            "source": "GENERATED",
        }
        if match_original_filename:
            lookup["original_filename"] = filename

        existing = Document.objects.filter(**lookup, sha256_hash=sha256_hash).first()
        if existing is not None:
            return existing, False

        version = Document.objects.filter(**lookup).count() + 1
        internal_code = f"{internal_code_prefix}-{invoice.internal_code}-{version:03d}"

        document = Document(
            internal_code=internal_code,
            document_direction=invoice.invoice_direction,
            document_kind=document_kind,
            source="GENERATED",
            original_filename=filename,
            issuer=invoice.issuer,
            related_contact=invoice.customer,
            related_invoice=invoice,
            status="STORED",
            created_by=created_by,
            mime_type=mime_type,
        )
        document.file.save(filename, ContentFile(payload_bytes), save=False)
        document.save()

        record_audit_event(
            actor=created_by,
            event_type=audit_event_type,
            entity_type="Invoice",
            entity_id=invoice.pk,
            message=audit_message,
            metadata=audit_metadata_builder(document),
        )
        return document, True
