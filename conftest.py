"""Global pytest configuration for eTaxFlow.

Placed at the repository root so it applies to both ``tests/`` and app-level
``*/tests.py`` suites, ensuring test runs never pollute ``media/``.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_media_root(settings, tmp_path):
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    settings.MEDIA_ROOT = str(media_dir)
