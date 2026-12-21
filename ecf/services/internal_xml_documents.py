from django.core.exceptions import ValidationError

from documents.services import store_generated_invoice_document
from .internal_invoice_xml import build_internal_invoice_xml


def generate_internal_xml_document(invoice, created_by=None):
    if invoice is None:
        raise ValidationError("Invoice must be provided.")

    xml_bytes = build_internal_invoice_xml(invoice).encode("utf-8")
    return store_generated_invoice_document(
        invoice=invoice,
        payload_bytes=xml_bytes,
        filename=f"internal-invoice-draft-{invoice.internal_code}.xml",
        internal_code_prefix="INTXML",
        document_kind="XML",
        mime_type="application/xml",
        audit_event_type="internal_xml_draft_generated",
        audit_message=f"Internal XML draft generated for invoice {invoice.internal_code}",
        audit_metadata_builder=lambda doc: {
            "document_id": doc.pk,
            "sha256": doc.sha256_hash,
        },
        created_by=created_by,
        match_original_filename=False,
    )
