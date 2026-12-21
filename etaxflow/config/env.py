"""Environment variable parsing helpers."""

from __future__ import annotations

import os


def env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).lower() in {"1", "true", "yes", "on"}


def env_csv(name: str, default: str = "") -> list[str]:
    return [part.strip() for part in os.getenv(name, default).split(",") if part.strip()]


def env_int(name: str, default: str) -> int:
    return int(os.getenv(name, default))
