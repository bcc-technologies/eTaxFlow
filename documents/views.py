from pathlib import PurePosixPath, PureWindowsPath

from django.conf import settings
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET

from .models import Document


@login_required(login_url="admin:login")
@permission_required("documents.view_document", raise_exception=True)
@require_GET
def download_document(request, document_id):
    document = get_object_or_404(Document, pk=document_id)
    stored_name = document.file.name or ""
    normalized_name = stored_name.replace("\\", "/")
    stored_path = PurePosixPath(normalized_name)
    if (
        not stored_name
        or stored_path.is_absolute()
        or PureWindowsPath(stored_name).drive
        or ".." in stored_path.parts
    ):
        raise Http404

    filename = PurePosixPath(document.original_filename.replace("\\", "/")).name or "document"

    if (
        getattr(settings, "MEDIA_STORAGE_BACKEND", "local") == "s3"
        and getattr(settings, "MEDIA_S3_REDIRECT_DOWNLOADS", True)
    ):
        storage = document.file.storage
        try:
            if not storage.exists(stored_name):
                raise Http404
            presigned_url = storage.url(
                stored_name,
                parameters={
                    "ResponseContentDisposition": f'attachment; filename="{filename}"',
                    "ResponseContentType": "application/octet-stream",
                },
                expire=getattr(settings, "MEDIA_S3_PRESIGNED_TTL", 60),
            )
        except SuspiciousFileOperation as exc:
            raise Http404 from exc
        response = HttpResponseRedirect(presigned_url)
        response["Cache-Control"] = "private, no-store"
        return response

    try:
        file_handle = document.file.open("rb")
    except (FileNotFoundError, SuspiciousFileOperation) as exc:
        raise Http404 from exc

    return FileResponse(
        file_handle,
        as_attachment=True,
        filename=filename,
        content_type="application/octet-stream",
    )
