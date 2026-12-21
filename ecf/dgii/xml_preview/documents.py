"""Persist Tipo 31 XML structure previews as internal Document records.

Does not create ECFDocument, signed XML, TrackId, or call DGII.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError

from documents.models import Document
from documents.services import store_generated_invoice_document
from ecf.dgii.field_catalogs.tipo_ecf_31 import COMPLIANCE_CLAIM
from ecf.dgii.xml_preview.tipo_ecf_31_preview import build_tipo31_xml_preview
from invoicing.models import Invoice

PREVIEW_FILENAME_PREFIX = "tipo31-preview-"
PREVIEW_INTERNAL_CODE_PREFIX = "T31PREV"


def generate_tipo31_preview_document(
    invoice: Invoice,
    *,
    created_by=None,
    allow_demo_encf: bool = False,
    require_signing_placeholder: bool = True,
) -> tuple[Document, bool]:
    """Build Tipo 31 preview XML and save/reuse a Document.

    Returns (document, created) where created is False when an identical
    preview Document (same invoice + hash + filename) already exists.
    """
    if invoice is None:
        raise ValidationError("Invoice must be provided.")

    xml_bytes = build_tipo31_xml_preview(
        invoice,
        allow_demo_encf=allow_demo_encf,
        require_signing_placeholder=require_signing_placeholder,
    )
    filename = f"{PREVIEW_FILENAME_PREFIX}{invoice.internal_code}.xml"

    return store_generated_invoice_document(
        invoice=invoice,
        payload_bytes=xml_bytes,
        filename=filename,
        internal_code_prefix=PREVIEW_INTERNAL_CODE_PREFIX,
        document_kind="XML",
        mime_type="application/xml",
        audit_event_type="tipo31_xml_preview_generated",
        audit_message=(
            f"Tipo 31 XML structure preview generated for invoice {invoice.internal_code}"
        ),
        audit_metadata_builder=lambda doc: {
            "document_id": doc.pk,
            "document_internal_code": doc.internal_code,
            "sha256": doc.sha256_hash,
            "allow_demo_encf": allow_demo_encf,
            "require_signing_placeholder": require_signing_placeholder,
            "compliance_status": COMPLIANCE_CLAIM,
            "preview_type": "STRUCTURE_PREVIEW_ONLY",
            "xml_signature": "NOT_IMPLEMENTED",
        },
        created_by=created_by,
        match_original_filename=True,
    )
