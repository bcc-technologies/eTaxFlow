"""Media & static storage configuration builder (local disk or S3/R2 object storage)."""

from __future__ import annotations

import os
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from etaxflow.config.env import env_bool, env_int


def build_storage_settings(*, debug: bool) -> dict[str, Any]:
    """Return storage-related Django settings (STORAGES and media flags)."""
    media_backend = os.getenv("MEDIA_STORAGE_BACKEND", "local").strip().lower()
    redirect_downloads = env_bool("MEDIA_S3_REDIRECT_DOWNLOADS", "true")
    presigned_ttl = env_int("MEDIA_S3_PRESIGNED_TTL", "60")

    if media_backend == "s3":
        bucket = os.getenv("MEDIA_S3_BUCKET_NAME", "").strip()
        if not bucket:
            raise ImproperlyConfigured(
                "MEDIA_S3_BUCKET_NAME is required when MEDIA_STORAGE_BACKEND=s3."
            )
        default_storage: dict[str, Any] = {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": {
                "bucket_name": bucket,
                "endpoint_url": os.getenv("MEDIA_S3_ENDPOINT_URL", "").strip() or None,
                "region_name": os.getenv("MEDIA_S3_REGION_NAME", "auto").strip() or "auto",
                "access_key": os.getenv("MEDIA_S3_ACCESS_KEY_ID", "").strip() or None,
                "secret_key": os.getenv("MEDIA_S3_SECRET_ACCESS_KEY", "").strip() or None,
                "querystring_auth": True,
                "querystring_expire": presigned_ttl,
                "default_acl": None,
                "file_overwrite": False,
                "addressing_style": os.getenv("MEDIA_S3_ADDRESSING_STYLE", "auto").strip() or "auto",
            },
        }
    elif media_backend == "local":
        default_storage = {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        }
    else:
        raise ImproperlyConfigured(
            f"Unsupported MEDIA_STORAGE_BACKEND={media_backend!r}. Use 'local' or 's3'."
        )

    return {
        "MEDIA_STORAGE_BACKEND": media_backend,
        "MEDIA_S3_REDIRECT_DOWNLOADS": redirect_downloads,
        "MEDIA_S3_PRESIGNED_TTL": presigned_ttl,
        "STORAGES": {
            "default": default_storage,
            "staticfiles": {
                "BACKEND": (
                    "whitenoise.storage.CompressedStaticFilesStorage"
                    if debug
                    else "whitenoise.storage.CompressedManifestStaticFilesStorage"
                ),
            },
        },
    }
