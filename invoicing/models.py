from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.db.models.signals import post_delete
from django.dispatch import receiver

from audit.services import record_audit_event
from invoicing.services import (
    VALID_INVOICE_TRANSITIONS,
    recalculate_invoice_totals,
    transition_invoice_status,
    validate_issued_invoice_immutability,
)


class Invoice(models.Model):
    INVOICE_DIRECTIONS = [("OUTBOUND", "Outbound"), ("INBOUND", "Inbound")]
    LIFECYCLE_STATUSES = [
        ("DRAFT", "Draft"),
        ("REVIEWED", "Reviewed"),
        ("APPROVED", "Approved"),
        ("ISSUED", "Issued"),
        ("CANCELLED", "Cancelled"),
        ("ARCHIVED", "Archived"),
    ]

    internal_code = models.CharField(max_length=50, unique=True)
    issuer = models.ForeignKey("organizations.Organization", on_delete=models.PROTECT, related_name="issued_invoices")
    customer = models.ForeignKey("contacts.Contact", on_delete=models.PROTECT, related_name="invoices")
    invoice_direction = models.CharField(max_length=20, choices=INVOICE_DIRECTIONS, default="OUTBOUND")
    lifecycle_status = models.CharField(max_length=20, choices=LIFECYCLE_STATUSES, default="DRAFT")
    currency = models.CharField(max_length=10, default="DOP")
    issue_date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    tax_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    discount_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    grand_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    official_ncf = models.CharField(max_length=50, null=True, blank=True)
    official_encf = models.CharField(max_length=50, null=True, blank=True)
    # Future DGII FechaVencimientoSecuencia source (nullable; not auto-populated).
    sequence_expiration_date = models.DateField(null=True, blank=True)
    income_type = models.ForeignKey(
        "fiscal.FiscalIncomeType",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    payment_type = models.ForeignKey(
        "fiscal.PaymentType",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    fiscal_document_type = models.CharField(max_length=50, null=True, blank=True)
    fiscal_document_type_ref = models.ForeignKey(
        "fiscal.FiscalDocumentType",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_invoices")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="approved_invoices")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["lifecycle_status", "issue_date"], name="inv_status_issue_idx"),
            models.Index(fields=["created_at"], name="inv_created_idx"),
            models.Index(fields=["official_ncf"], name="inv_official_ncf_idx"),
            models.Index(fields=["official_encf"], name="inv_official_encf_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["official_encf"],
                condition=Q(official_encf__isnull=False) & ~Q(official_encf=""),
                name="uniq_invoice_nonempty_official_encf",
            ),
        ]

    VALID_TRANSITIONS = VALID_INVOICE_TRANSITIONS

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        old = (
            Invoice.objects.only(
                "lifecycle_status",
                "customer_id",
                "issue_date",
                "official_ncf",
                "official_encf",
                "fiscal_document_type_ref_id",
            )
            .filter(pk=self.pk)
            .first()
            if not is_new
            else None
        )
        validate_issued_invoice_immutability(old, self)

        status_changed = bool(old and old.lifecycle_status != self.lifecycle_status)
        actor = getattr(self, "_transition_actor", self.created_by)
        if hasattr(self, "_transition_actor"):
            del self._transition_actor

        with transaction.atomic():
            super().save(*args, **kwargs)
            if status_changed:
                record_audit_event(
                    event_type="invoice_status_changed",
                    entity_type="Invoice",
                    entity_id=self.pk,
                    message=f"Invoice status changed from {old.lifecycle_status} to {self.lifecycle_status}",
                    metadata={"from_status": old.lifecycle_status, "to_status": self.lifecycle_status},
                    actor=actor,
                )

        if not is_new and not status_changed and kwargs.get("update_fields") is None:
            self._recalculate_totals()

    def _recalculate_totals(self):
        recalculate_invoice_totals(self)

    def __str__(self):
        return self.internal_code

    def _transition_status(self, to_status, actor=None, require_approver=False):
        transition_invoice_status(
            self,
            to_status,
            actor=actor,
            require_approver=require_approver,
        )

    def mark_reviewed(self):
        self._transition_status("REVIEWED")

    def approve_invoice(self, approving_user):
        self._transition_status("APPROVED", actor=approving_user, require_approver=True)

    def issue_invoice(self):
        self._transition_status("ISSUED")

    def cancel_invoice(self):
        self._transition_status("CANCELLED")

    def archive_invoice(self):
        self._transition_status("ARCHIVED")


class ProductService(models.Model):
    ITEM_TYPES = [("PRODUCT", "Product"), ("SERVICE", "Service")]

    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    item_type = models.CharField(max_length=20, choices=ITEM_TYPES, default="SERVICE")
    default_unit = models.ForeignKey(
        "fiscal.UnitOfMeasure",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="product_services",
    )
    default_tax_rate = models.ForeignKey(
        "fiscal.TaxRate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="product_services",
    )
    default_unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    line_order = models.PositiveIntegerField(default=1)
    product_service = models.ForeignKey(
        "invoicing.ProductService",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="invoice_lines",
    )
    unit = models.ForeignKey(
        "fiscal.UnitOfMeasure",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="invoice_lines",
    )
    tax_rate_ref = models.ForeignKey(
        "fiscal.TaxRate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="invoice_lines",
    )
    billing_indicator = models.ForeignKey(
        "fiscal.BillingIndicator",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="invoice_lines",
    )
    description = models.CharField(max_length=255)
    item_code_snapshot = models.CharField(max_length=50, null=True, blank=True)
    item_name_snapshot = models.CharField(max_length=255, null=True, blank=True)
    unit_snapshot = models.CharField(max_length=20, null=True, blank=True)
    tax_rate_snapshot = models.CharField(max_length=50, null=True, blank=True)
    currency_snapshot = models.CharField(max_length=10, null=True, blank=True)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1.00"))
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

    def save(self, *args, **kwargs):
        if self.invoice and self.invoice.lifecycle_status == "ISSUED" and not getattr(self, "_allow_issued_edit", False):
            raise ValidationError("Cannot edit invoice lines for an issued invoice.")

        if self.product_service:
            if not self.item_code_snapshot:
                self.item_code_snapshot = self.product_service.code
            if not self.item_name_snapshot:
                self.item_name_snapshot = self.product_service.name
            if not self.unit and self.product_service.default_unit:
                self.unit = self.product_service.default_unit
            if self.unit and not self.unit_snapshot:
                self.unit_snapshot = self.unit.code
            if self.product_service.default_unit_price and self.unit_price == Decimal("0.00"):
                self.unit_price = self.product_service.default_unit_price
            if self.product_service.default_tax_rate and self.tax_rate == Decimal("0.00"):
                self.tax_rate = self.product_service.default_tax_rate.rate
            if self.product_service.default_tax_rate and not self.tax_rate_snapshot:
                self.tax_rate_snapshot = self.product_service.default_tax_rate.code

        if self.unit and not self.unit_snapshot:
            self.unit_snapshot = self.unit.code
        if self.tax_rate_ref:
            if self.tax_rate == Decimal("0.00"):
                self.tax_rate = self.tax_rate_ref.rate
            if not self.tax_rate_snapshot:
                self.tax_rate_snapshot = self.tax_rate_ref.code
        if self.invoice and not self.currency_snapshot:
            self.currency_snapshot = self.invoice.currency

        if self.tax_amount == Decimal("0.00") and self.tax_rate != Decimal("0.00"):
            self.tax_amount = (self.quantity * self.unit_price) * (self.tax_rate / Decimal("100"))

        self.line_total = (self.quantity * self.unit_price) - self.discount_amount + self.tax_amount

        super().save(*args, **kwargs)
        self.invoice._recalculate_totals()

    def delete(self, *args, **kwargs):
        if self.invoice_id and self.invoice.lifecycle_status == "ISSUED" and not getattr(self, "_allow_issued_edit", False):
            raise ValidationError("Cannot delete invoice lines for an issued invoice.")
        return super().delete(*args, **kwargs)

    class Meta:
        ordering = ["line_order"]

    def __str__(self):
        return self.description


@receiver(post_delete, sender=InvoiceLine)
def _recalculate_invoice_totals_on_line_delete(sender, instance, **kwargs):
    if not instance.invoice_id:
        return
    invoice = Invoice.objects.filter(pk=instance.invoice_id).first()
    if invoice is not None:
        invoice._recalculate_totals()
