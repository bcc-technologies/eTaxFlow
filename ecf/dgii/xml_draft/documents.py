"""Persist schema-aligned unsigned Tipo 31 drafts as internal Documents.

Does not create ECFDocument, signed XML, TrackId, or call DGII.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError

from documents.models import Document
from documents.services import store_generated_invoice_document
from ecf.dgii.field_catalogs.tipo_ecf_31 import COMPLIANCE_CLAIM
from ecf.dgii.xml_draft.tipo_ecf_31_unsigned import (
    build_tipo31_unsigned_draft_diagnostics,
    build_tipo31_unsigned_xml_draft,
)
from invoicing.models import Invoice

DRAFT_FILENAME_PREFIX = "tipo31-unsigned-draft-"
DRAFT_INTERNAL_CODE_PREFIX = "T31USGN"


def generate_tipo31_unsigned_draft_document(
    invoice: Invoice,
    *,
    created_by=None,
    allow_demo_encf: bool = False,
    require_signing_placeholder: bool = True,
) -> tuple[Document, bool]:
    """Build unsigned Tipo 31 draft XML and save/reuse a Document.

    Returns (document, created).
    """
    if invoice is None:
        raise ValidationError("Invoice must be provided.")

    xml_bytes = build_tipo31_unsigned_xml_draft(
        invoice,
        allow_demo_encf=allow_demo_encf,
        require_signing_placeholder=require_signing_placeholder,
    )
    diagnostics = build_tipo31_unsigned_draft_diagnostics(
        invoice,
        allow_demo_encf=allow_demo_encf,
        require_signing_placeholder=require_signing_placeholder,
    )
    filename = f"{DRAFT_FILENAME_PREFIX}{invoice.internal_code}.xml"

    return store_generated_invoice_document(
        invoice=invoice,
        payload_bytes=xml_bytes,
        filename=filename,
        internal_code_prefix=DRAFT_INTERNAL_CODE_PREFIX,
        document_kind="XML",
        mime_type="application/xml",
        audit_event_type="tipo31_unsigned_draft_generated",
        audit_message=(
            f"Tipo 31 unsigned schema-aligned draft generated for "
            f"invoice {invoice.internal_code}"
        ),
        audit_metadata_builder=lambda doc: {
            "document_id": doc.pk,
            "document_internal_code": doc.internal_code,
            "sha256": doc.sha256_hash,
            "allow_demo_encf": allow_demo_encf,
            "require_signing_placeholder": require_signing_placeholder,
            "compliance_status": COMPLIANCE_CLAIM,
            "draft_type": diagnostics.draft_type,
            "missing_required_fields": diagnostics.missing_required_fields,
            "signature_present": False,
            "dgii_submission_allowed": False,
        },
        created_by=created_by,
        match_original_filename=True,
    )
