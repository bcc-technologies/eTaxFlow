"""Centralized audit event recording service.

Provides a single entry point for creating immutable AuditEvent records so
cross-cutting concerns (structured logging, future hash-chaining, retention
metadata) can evolve in one place without duplicating ORM calls across apps.
"""

from __future__ import annotations

from typing import Any

from audit.models import AuditEvent


def record_audit_event(
    *,
    event_type: str,
    entity_type: str,
    entity_id: int | None = None,
    message: str = "",
    metadata: dict[str, Any] | None = None,
    actor=None,
) -> AuditEvent:
    """Persist an AuditEvent record."""
    return AuditEvent.objects.create(
        actor=actor,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        message=message,
        metadata=metadata or {},
    )
