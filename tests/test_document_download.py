import hashlib
import tempfile

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from documents.admin import DocumentAdmin
from documents.models import Document


class DocumentDownloadTests(TestCase):
    content = b"private document bytes\x00\x01"

    def setUp(self):
        self.media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_dir.cleanup)
        media_settings = override_settings(MEDIA_ROOT=self.media_dir.name)
        media_settings.enable()
        self.addCleanup(media_settings.disable)

        self.user = get_user_model().objects.create_user(
            username="document-viewer",
            password="test-password",
        )
        self.user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="documents",
                codename="view_document",
            )
        )
        self.document = Document.objects.create(
            internal_code="BCC-DOC-2026-000001",
            document_direction="INBOUND",
            document_kind="PDF",
            source="MANUAL_UPLOAD",
            original_filename="private-document.pdf",
            file=SimpleUploadedFile(
                "private-document.pdf",
                self.content,
                content_type="application/pdf",
            ),
        )
        self.download_url = reverse(
            "document_download",
            args=[self.document.pk],
        )
        self.client.force_login(self.user)

    def test_authorized_user_downloads_document_content_intact(self):
        response = self.client.get(self.download_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/octet-stream")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertEqual(b"".join(response.streaming_content), self.content)
        self.assertEqual(self.document.sha256_hash, hashlib.sha256(self.content).hexdigest())

    def test_anonymous_user_cannot_download_document(self):
        self.client.logout()

        response = self.client.get(self.download_url)

        self.assertEqual(response.status_code, 302)

    def test_authenticated_user_without_view_permission_is_denied(self):
        user_without_permission = get_user_model().objects.create_user(
            username="no-document-permission",
            password="test-password",
        )
        self.client.force_login(user_without_permission)

        response = self.client.get(self.download_url)

        self.assertEqual(response.status_code, 403)

    def test_missing_file_returns_404(self):
        self.document.file.storage.delete(self.document.file.name)

        response = self.client.get(self.download_url)

        self.assertEqual(response.status_code, 404)

    def test_path_traversal_in_stored_name_is_rejected(self):
        Document.objects.filter(pk=self.document.pk).update(file="../../secrets.txt")

        response = self.client.get(self.download_url)

        self.assertEqual(response.status_code, 404)

    def test_media_url_does_not_serve_uploaded_files(self):
        response = self.client.get(f"/media/{self.document.file.name}")

        self.assertEqual(response.status_code, 404)

    def test_admin_has_secure_download_link_for_existing_document(self):
        document_admin = DocumentAdmin(Document, admin.site)

        link = document_admin.download_link(self.document)

        self.assertIn(f'href="{self.download_url}"', link)
