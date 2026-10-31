from pathlib import PurePosixPath, PureWindowsPath

from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404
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

    try:
        file_handle = document.file.open("rb")
    except (FileNotFoundError, SuspiciousFileOperation) as exc:
        raise Http404 from exc

    filename = PurePosixPath(document.original_filename.replace("\\", "/")).name
    return FileResponse(
        file_handle,
        as_attachment=True,
        filename=filename or "document",
        content_type="application/octet-stream",
    )
