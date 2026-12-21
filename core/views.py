"""Core HTTP views."""

from django.db import DatabaseError, connection
from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_GET


@require_GET
def healthz(request: HttpRequest) -> HttpResponse:
    """
    Liveness probe for container orchestrators and PaaS hosts.

    Returns HTTP 200 with no authentication, no DGII activity, and no
    database reads or writes.
    """
    return HttpResponse("ok", content_type="text/plain", status=200)


@require_GET
def readyz(request: HttpRequest) -> HttpResponse:
    """
    Readiness probe verifying database connectivity without exposing secrets
    or invoice data. Fails closed with HTTP 503 if the database is unreachable.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except DatabaseError:
        return HttpResponse("unavailable", content_type="text/plain", status=503)
    return HttpResponse("ok", content_type="text/plain", status=200)
