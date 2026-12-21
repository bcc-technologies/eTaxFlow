"""Electronic fiscal (e-CF / e-NCF) Django Admin actions attached to InvoiceAdmin.

Lives in the ``ecf`` layer so ``invoicing`` stays cleanly decoupled from ``ecf``
and ``fiscal.services`` (preserving an acyclic app dependency graph).
"""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.utils.translation import gettext_lazy as _

from ecf.dgii.xml_draft.documents import generate_tipo31_unsigned_draft_document
from ecf.dgii.xml_draft.tipo_ecf_31_unsigned import Tipo31UnsignedDraftError
from ecf.dgii.xml_preview.documents import generate_tipo31_preview_document
from ecf.dgii.xml_preview.tipo_ecf_31_preview import Tipo31XmlPreviewError
from ecf.services.internal_xml_documents import generate_internal_xml_document
from ecf.services.signing_placeholder import (
    SigningPlaceholderError,
    prepare_signing_placeholder,
)
from fiscal.services.encf_sequences import ENCFAllocationError, allocate_next_encf


def _ecf_document_id(invoice):
    try:
        return invoice.ecf_document.pk
    except ObjectDoesNotExist:
        return None


def action_generate_internal_xml_drafts(modeladmin, request, queryset):
    modeladmin._perform_action(
        request,
        queryset,
        lambda invoice: generate_internal_xml_document(invoice, created_by=request.user),
        "Generated internal XML draft documents for selected invoices.",
    )


action_generate_internal_xml_drafts.short_description = "Generate internal XML draft documents"


def action_allocate_demo_encf(modeladmin, request, queryset):
    """Explicit demo-only allocation; never silent production allocation."""
    errors = []
    allocated = []
    for invoice in queryset:
        try:
            value = allocate_next_encf(
                invoice,
                actor=request.user,
                allow_demo=True,
            )
            allocated.append(f"{invoice.internal_code} -> {value}")
        except (ValidationError, ENCFAllocationError) as exc:
            msgs = getattr(exc, "messages", None) or [str(exc)]
            errors.append(f"{invoice.internal_code}: {'; '.join(msgs)}")
    if allocated:
        modeladmin.message_user(
            request,
            _("Allocated demo eNCF (NOT DGII-authorized): ") + "; ".join(allocated),
            level=messages.SUCCESS,
        )
    if errors:
        modeladmin.message_user(
            request,
            _("Some demo eNCF allocations failed:"),
            level=messages.ERROR,
        )
        for error in errors:
            modeladmin.message_user(request, error, level=messages.ERROR)


action_allocate_demo_encf.short_description = (
    "Allocate demo eNCF from configured range (NOT DGII-authorized)"
)


def action_prepare_signing_placeholder(modeladmin, request, queryset):
    """Prepare FechaHoraFirma placeholder only — never real signing/submission."""
    errors = []
    prepared = []
    for invoice in queryset:
        try:
            before_status = invoice.lifecycle_status
            ecf = prepare_signing_placeholder(
                invoice,
                actor=request.user,
                note="Admin action: local signing placeholder only; no real digital signature.",
            )
            invoice.refresh_from_db()
            if invoice.lifecycle_status != before_status:
                errors.append(
                    f"{invoice.internal_code}: lifecycle_status unexpectedly changed "
                    f"from {before_status} to {invoice.lifecycle_status}"
                )
                continue
            prepared.append(
                f"{invoice.internal_code} -> ECF#{ecf.pk} ({ecf.signing_status})"
            )
        except (ValidationError, SigningPlaceholderError) as exc:
            msgs = getattr(exc, "messages", None) or [str(exc)]
            errors.append(f"{invoice.internal_code}: {'; '.join(msgs)}")
    if prepared:
        modeladmin.message_user(
            request,
            _("Prepared signing placeholder (NOT real signing): ") + "; ".join(prepared),
            level=messages.SUCCESS,
        )
    if errors:
        modeladmin.message_user(
            request,
            _("Some signing placeholder preparations failed:"),
            level=messages.ERROR,
        )
        for error in errors:
            modeladmin.message_user(request, error, level=messages.ERROR)


action_prepare_signing_placeholder.short_description = (
    "Prepare signing placeholder (NOT real digital signing)"
)


def action_generate_tipo31_xml_preview(modeladmin, request, queryset):
    """Non-production Tipo 31 structure preview only — never signs/submits."""
    errors = []
    generated = []
    for invoice in queryset:
        try:
            before_status = invoice.lifecycle_status
            before_ecf_id = _ecf_document_id(invoice)
            document, created = generate_tipo31_preview_document(
                invoice,
                created_by=request.user,
                allow_demo_encf=True,
                require_signing_placeholder=True,
            )
            invoice.refresh_from_db()
            if invoice.lifecycle_status != before_status:
                errors.append(
                    f"{invoice.internal_code}: lifecycle_status unexpectedly changed "
                    f"from {before_status} to {invoice.lifecycle_status}"
                )
                continue
            after_ecf_id = _ecf_document_id(invoice)
            if before_ecf_id is None and after_ecf_id is not None:
                errors.append(
                    f"{invoice.internal_code}: preview unexpectedly created ECFDocument"
                )
                continue
            verb = "created" if created else "reused"
            generated.append(
                f"{invoice.internal_code} -> {document.internal_code} ({verb})"
            )
        except (ValidationError, Tipo31XmlPreviewError) as exc:
            msgs = getattr(exc, "messages", None) or [str(exc)]
            errors.append(f"{invoice.internal_code}: {'; '.join(msgs)}")
    if generated:
        modeladmin.message_user(
            request,
            _("Tipo 31 XML preview (NOT_DGII_COMPLIANT): ") + "; ".join(generated),
            level=messages.SUCCESS,
        )
    if errors:
        modeladmin.message_user(
            request,
            _("Some Tipo 31 XML preview generations failed:"),
            level=messages.ERROR,
        )
        for error in errors:
            modeladmin.message_user(request, error, level=messages.ERROR)


action_generate_tipo31_xml_preview.short_description = "Generate Tipo 31 XML preview"


def action_generate_tipo31_unsigned_draft(modeladmin, request, queryset):
    """Schema-aligned unsigned Tipo 31 draft — never signs/submits/allocates eNCF."""
    errors = []
    generated = []
    for invoice in queryset:
        try:
            before_status = invoice.lifecycle_status
            before_ecf_id = _ecf_document_id(invoice)
            before_encf = invoice.official_encf
            document, created = generate_tipo31_unsigned_draft_document(
                invoice,
                created_by=request.user,
                allow_demo_encf=True,
                require_signing_placeholder=True,
            )
            invoice.refresh_from_db()
            if invoice.lifecycle_status != before_status:
                errors.append(
                    f"{invoice.internal_code}: lifecycle_status unexpectedly changed "
                    f"from {before_status} to {invoice.lifecycle_status}"
                )
                continue
            if invoice.official_encf != before_encf:
                errors.append(
                    f"{invoice.internal_code}: official_encf unexpectedly changed"
                )
                continue
            after_ecf_id = _ecf_document_id(invoice)
            if before_ecf_id is None and after_ecf_id is not None:
                errors.append(
                    f"{invoice.internal_code}: draft unexpectedly created ECFDocument"
                )
                continue
            verb = "created" if created else "reused"
            generated.append(
                f"{invoice.internal_code} -> {document.internal_code} ({verb})"
            )
        except (ValidationError, Tipo31UnsignedDraftError) as exc:
            msgs = getattr(exc, "messages", None) or [str(exc)]
            errors.append(f"{invoice.internal_code}: {'; '.join(msgs)}")
    if generated:
        modeladmin.message_user(
            request,
            _("Tipo 31 unsigned draft (NOT_DGII_COMPLIANT): ") + "; ".join(generated),
            level=messages.SUCCESS,
        )
    if errors:
        modeladmin.message_user(
            request,
            _("Some Tipo 31 unsigned draft generations failed:"),
            level=messages.ERROR,
        )
        for error in errors:
            modeladmin.message_user(request, error, level=messages.ERROR)


action_generate_tipo31_unsigned_draft.short_description = "Generate Tipo 31 unsigned draft"


ECF_INVOICE_ADMIN_ACTIONS = {
    "action_generate_internal_xml_drafts": action_generate_internal_xml_drafts,
    "action_allocate_demo_encf": action_allocate_demo_encf,
    "action_prepare_signing_placeholder": action_prepare_signing_placeholder,
    "action_generate_tipo31_xml_preview": action_generate_tipo31_xml_preview,
    "action_generate_tipo31_unsigned_draft": action_generate_tipo31_unsigned_draft,
}
