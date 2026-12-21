"""Invoice domain workflow and totals calculation services.

Separates invoice lifecycle state transitions, immutability checks, and SQL
total aggregation from ORM model definitions so business rules can be tested,
reused, and evolved independently of Django Admin or models.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.db.models.functions import Coalesce

VALID_INVOICE_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"REVIEWED", "CANCELLED"},
    "REVIEWED": {"APPROVED", "CANCELLED"},
    "APPROVED": {"ISSUED", "CANCELLED"},
    "ISSUED": {"ARCHIVED"},
    "CANCELLED": {"ARCHIVED"},
    "ARCHIVED": set(),
}


def validate_issued_invoice_immutability(old, invoice) -> None:
    """Prevent protected fiscal header edits on an already-issued invoice."""
    if not (old and old.lifecycle_status == "ISSUED" and invoice.lifecycle_status == "ISSUED"):
        return
    if old.customer_id != invoice.customer_id:
        raise ValidationError("Issued invoices cannot change customer.")
    if old.issue_date != invoice.issue_date:
        raise ValidationError("Issued invoices cannot change issue date.")
    if old.official_ncf != invoice.official_ncf:
        raise ValidationError("Issued invoices cannot change official NCF.")
    if old.official_encf != invoice.official_encf:
        raise ValidationError("Issued invoices cannot change official e-NCF.")
    if old.fiscal_document_type_ref_id != invoice.fiscal_document_type_ref_id:
        raise ValidationError("Issued invoices cannot change fiscal document type.")


def recalculate_invoice_totals(invoice) -> None:
    """Recompute invoice totals in a single SQL aggregate query."""
    zero = Decimal("0.00")
    totals = invoice.lines.aggregate(
        subtotal=Coalesce(
            Sum(
                ExpressionWrapper(
                    F("quantity") * F("unit_price"),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                )
            ),
            zero,
        ),
        discount_total=Coalesce(Sum("discount_amount"), zero),
        tax_total=Coalesce(Sum("tax_amount"), zero),
    )
    subtotal = Decimal(totals["subtotal"]).quantize(zero, rounding=ROUND_HALF_UP)
    discount_total = Decimal(totals["discount_total"]).quantize(zero, rounding=ROUND_HALF_UP)
    tax_total = Decimal(totals["tax_total"]).quantize(zero, rounding=ROUND_HALF_UP)
    grand_total = (subtotal - discount_total + tax_total).quantize(zero, rounding=ROUND_HALF_UP)
    invoice.subtotal = subtotal
    invoice.tax_total = tax_total
    invoice.discount_total = discount_total
    invoice.grand_total = grand_total
    invoice.__class__.objects.filter(pk=invoice.pk).update(
        subtotal=subtotal,
        tax_total=tax_total,
        discount_total=discount_total,
        grand_total=grand_total,
    )


def transition_invoice_status(
    invoice,
    to_status: str,
    *,
    actor=None,
    require_approver: bool = False,
) -> None:
    """Enforce invoice lifecycle state transitions and persist the new status."""
    allowed = VALID_INVOICE_TRANSITIONS.get(invoice.lifecycle_status, set())
    if to_status not in allowed:
        raise ValidationError(
            f"Cannot transition invoice from {invoice.lifecycle_status} to {to_status}."
        )

    if to_status == "APPROVED" and require_approver and not actor:
        raise ValidationError("Approval requires an approving user.")

    if to_status == "ISSUED":
        if not invoice.lines.exists():
            raise ValidationError("Issued invoice must have at least one invoice line.")
        if invoice.grand_total <= Decimal("0.00"):
            raise ValidationError("Issued invoice must have a positive grand total.")

    invoice.lifecycle_status = to_status
    if to_status == "APPROVED":
        invoice.approved_by = actor
    if actor is not None:
        invoice._transition_actor = actor
    invoice.save()
