"""Database configuration builder (PostgreSQL in staging/prod, SQLite in local dev)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from etaxflow.config.env import env_bool, env_int


def build_databases_config(*, base_dir: Path, debug: bool) -> dict[str, dict[str, Any]]:
    """Build Django DATABASES dict with fail-closed PostgreSQL enforcement when DEBUG=false."""
    database_url = os.getenv("DATABASE_URL", "").strip()
    conn_max_age = env_int("DATABASE_CONN_MAX_AGE", "600")
    if database_url:
        import dj_database_url

        return {
            "default": dj_database_url.parse(
                database_url,
                conn_max_age=conn_max_age,
                conn_health_checks=True,
                ssl_require=env_bool("DATABASE_SSL_REQUIRE", "false" if debug else "true"),
            )
        }
    if not debug:
        raise ImproperlyConfigured(
            "DATABASE_URL is required when DEBUG=false. SQLite fallback is disabled in staging."
        )
    return {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": base_dir / "db.sqlite3",
        }
    }
