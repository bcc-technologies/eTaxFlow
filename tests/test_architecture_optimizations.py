"""Tests for architecture, data integrity, concurrency, caching, and storage optimizations."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, IntegrityError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from audit.admin import AuditEventAdmin
from audit.models import AuditEvent
from contacts.models import Contact
from core.seed_demo import DEMO_ISSUER_RNC
from documents.admin import DocumentAdmin
from documents.models import Document
from ecf.admin import ECFDocumentAdmin
from ecf.dgii.xsd.validation import _compile_schema_cached
from ecf.models import ECFDocument
from fiscal.admin import ENCFSequenceRangeAdmin
from fiscal.models import ENCFSequenceRange, InternalDocumentCode
from invoicing.admin import InvoiceAdmin, InvoiceLineAdmin, ProductServiceAdmin
from invoicing.models import Invoice, InvoiceLine, ProductService
from organizations.models import Organization


class DataIntegrityAndEfficiencyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="opt-tester",
            password="test-password",
        )
        self.issuer = Organization.objects.create(
            legal_name="BCC Technologies",
            commercial_name="BCC Technologies",
            rnc=DEMO_ISSUER_RNC,
        )
        self.customer = Contact.objects.create(
            contact_type="CLIENT",
            legal_name="Opt Client S.R.L.",
            commercial_name="Opt Client",
            rnc_or_id="131000099",
        )

    def _make_invoice(self, code: str, *, official_encf: str | None = None) -> Invoice:
        return Invoice.objects.create(
            issuer=self.issuer,
            customer=self.customer,
            invoice_direction="OUTBOUND",
            lifecycle_status="DRAFT",
            currency="DOP",
            issue_date="2026-08-01",
            created_by=self.user,
            internal_code=code,
            official_encf=official_encf,
        )

    def test_deleting_invoice_line_recalculates_invoice_totals(self):
        invoice = self._make_invoice("BCC-AR-2026-009001")
        line1 = InvoiceLine.objects.create(
            invoice=invoice,
            line_order=1,
            description="Line 1",
            quantity=Decimal("2.00"),
            unit_price=Decimal("100.00"),
            discount_amount=Decimal("0.00"),
            tax_rate=Decimal("18.00"),
        )
        InvoiceLine.objects.create(
            invoice=invoice,
            line_order=2,
            description="Line 2",
            quantity=Decimal("1.00"),
            unit_price=Decimal("50.00"),
            discount_amount=Decimal("0.00"),
            tax_rate=Decimal("18.00"),
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.subtotal, Decimal("250.00"))
        self.assertEqual(invoice.grand_total, Decimal("295.00"))

        line1.delete()
        invoice.refresh_from_db()
        self.assertEqual(invoice.subtotal, Decimal("50.00"))
        self.assertEqual(invoice.tax_total, Decimal("9.00"))
        self.assertEqual(invoice.grand_total, Decimal("59.00"))

    def test_deleting_line_from_issued_invoice_is_rejected(self):
        invoice = self._make_invoice("BCC-AR-2026-009002")
        line = InvoiceLine.objects.create(
            invoice=invoice,
            description="Issued item",
            quantity=Decimal("1.00"),
            unit_price=Decimal("100.00"),
            tax_rate=Decimal("18.00"),
        )
        invoice.mark_reviewed()
        invoice.approve_invoice(self.user)
        invoice.issue_invoice()

        with self.assertRaises(ValidationError):
            line.delete()

    def test_official_encf_partial_unique_constraint(self):
        # Multiple invoices without official_encf (NULL or empty) are allowed.
        self._make_invoice("BCC-AR-2026-009010", official_encf=None)
        self._make_invoice("BCC-AR-2026-009011", official_encf=None)
        self._make_invoice("BCC-AR-2026-009012", official_encf="")
        self._make_invoice("BCC-AR-2026-009013", official_encf="")

        # Duplicate non-empty official_encf must be rejected by the DB.
        self._make_invoice("BCC-AR-2026-009014", official_encf="E310000009999")
        with self.assertRaises(IntegrityError):
            self._make_invoice("BCC-AR-2026-009015", official_encf="E310000009999")

    def test_internal_document_code_atomic_monotonic(self):
        codes = [InternalDocumentCode.generate_code("OPT", 2026) for _ in range(5)]
        self.assertEqual(
            codes,
            [
                "BCC-OPT-2026-000001",
                "BCC-OPT-2026-000002",
                "BCC-OPT-2026-000003",
                "BCC-OPT-2026-000004",
                "BCC-OPT-2026-000005",
            ],
        )

    def test_document_save_skips_rehashing_on_metadata_only_update(self):
        payload = b"chunked-hash-test-content"
        doc = Document.objects.create(
            internal_code="BCC-DOC-2026-009001",
            document_direction="INBOUND",
            document_kind="PDF",
            source="MANUAL_UPLOAD",
            original_filename="test.pdf",
            file=SimpleUploadedFile("test.pdf", payload, content_type="application/pdf"),
            created_by=self.user,
        )
        expected_hash = hashlib.sha256(payload).hexdigest()
        self.assertEqual(doc.sha256_hash, expected_hash)

        with patch.object(Document, "_compute_file_metadata") as mock_hash:
            doc.status = "STORED"
            doc.save()
            mock_hash.assert_not_called()

        doc.refresh_from_db()
        self.assertEqual(doc.status, "STORED")
        self.assertEqual(doc.sha256_hash, expected_hash)

    def test_audit_event_admin_is_immutable(self):
        rf = RequestFactory()
        request = rf.get("/admin/audit/auditevent/")
        request.user = self.user
        audit_admin = AuditEventAdmin(AuditEvent, admin.site)
        self.assertFalse(audit_admin.has_add_permission(request))
        self.assertFalse(audit_admin.has_change_permission(request))
        self.assertFalse(audit_admin.has_delete_permission(request))
        self.assertEqual(audit_admin.list_select_related, ("actor",))

    def test_core_admins_define_list_select_related(self):
        self.assertTrue(InvoiceAdmin(Invoice, admin.site).list_select_related)
        self.assertTrue(ProductServiceAdmin(ProductService, admin.site).list_select_related)
        self.assertTrue(InvoiceLineAdmin(InvoiceLine, admin.site).list_select_related)
        self.assertTrue(DocumentAdmin(Document, admin.site).list_select_related)
        self.assertTrue(ECFDocumentAdmin(ECFDocument, admin.site).list_select_related)
        self.assertTrue(ENCFSequenceRangeAdmin(ENCFSequenceRange, admin.site).list_select_related)

    def test_xsd_compiler_exposes_lru_cache(self):
        self.assertTrue(hasattr(_compile_schema_cached, "cache_info"))


class ReadinessAndS3DownloadTests(TestCase):
    def test_readyz_returns_200_when_database_is_available(self):
        client = Client()
        response = client.get("/readyz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ok")

    def test_readyz_returns_503_when_database_fails(self):
        client = Client()
        with patch("core.views.connection.cursor", side_effect=DatabaseError("db down")):
            response = client.get("/readyz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"unavailable")

    def test_s3_download_redirects_to_presigned_url(self):
        user = get_user_model().objects.create_user(
            username="s3-viewer",
            password="test-password",
        )
        user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="documents",
                codename="view_document",
            )
        )
        doc = Document.objects.create(
            internal_code="BCC-DOC-2026-009099",
            document_direction="INBOUND",
            document_kind="PDF",
            source="MANUAL_UPLOAD",
            original_filename="invoice.pdf",
            file=SimpleUploadedFile("invoice.pdf", b"%PDF-1.4", content_type="application/pdf"),
            created_by=user,
        )
        self.client.force_login(user)

        fake_storage = MagicMock()
        fake_storage.exists.return_value = True
        fake_storage.url.return_value = "https://r2.example.invalid/signed/invoice.pdf?X-Amz-Signature=demo"

        with override_settings(
            MEDIA_STORAGE_BACKEND="s3",
            MEDIA_S3_REDIRECT_DOWNLOADS=True,
            MEDIA_S3_PRESIGNED_TTL=60,
        ):
            file_field = Document._meta.get_field("file")
            with patch.object(file_field, "storage", new=fake_storage):
                response = self.client.get(reverse("document_download", args=[doc.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            "https://r2.example.invalid/signed/invoice.pdf?X-Amz-Signature=demo",
        )
        self.assertEqual(response["Cache-Control"], "private, no-store")


class ModularityAndDependencyBoundaryTests(TestCase):
    def test_invoice_admin_receives_ecf_extension_actions_without_circular_import(self):
        actions = set(InvoiceAdmin.actions or [])
        self.assertTrue(
            {
                "action_generate_internal_xml_drafts",
                "action_allocate_demo_encf",
                "action_prepare_signing_placeholder",
                "action_generate_tipo31_xml_preview",
                "action_generate_tipo31_unsigned_draft",
            }.issubset(actions)
        )

    def test_runtime_app_dependency_graph_is_acyclic(self):
        import ast
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        domain_apps = [
            "audit",
            "organizations",
            "contacts",
            "fiscal",
            "documents",
            "invoicing",
            "ecf",
            "core",
        ]
        graph = {app: set() for app in domain_apps}
        for app in domain_apps:
            for path in (root / app).rglob("*.py"):
                if "__pycache__" in path.parts or path.name == "tests.py":
                    continue
                tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
                for node in tree.body:
                    if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
                        continue
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Import):
                            for alias in sub.names:
                                top = alias.name.split(".")[0]
                                if top in graph and top != app:
                                    graph[app].add(top)
                        elif isinstance(sub, ast.ImportFrom) and sub.module:
                            top = sub.module.split(".")[0]
                            if top in graph and top != app:
                                graph[app].add(top)

        # Verify no cycles via DFS.
        visiting, visited = set(), set()

        def has_cycle(node):
            if node in visiting:
                return True
            if node in visited:
                return False
            visiting.add(node)
            for nxt in graph[node]:
                if has_cycle(nxt):
                    return True
            visiting.remove(node)
            visited.add(node)
            return False

        for app in domain_apps:
            self.assertFalse(has_cycle(app), f"Circular app dependency detected involving {app}: {graph}")

    def test_dgii_core_is_isolated_from_offline_labs(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        dgii_root = root / "ecf" / "dgii"
        labs_dir = dgii_root / "labs"

        # No lab files should remain directly in ecf/dgii/ root.
        self.assertEqual(list(dgii_root.glob("*lab*.py")), [])
        self.assertGreaterEqual(len(list(labs_dir.glob("*lab*.py"))), 24)

        # Core ecf/dgii modules must never import from ecf.dgii.labs.
        for path in dgii_root.rglob("*.py"):
            if "__pycache__" in path.parts or labs_dir in path.parents:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn(
                "ecf.dgii.labs",
                text,
                f"Core module {path.as_posix()} must not depend on ecf.dgii.labs",
            )

