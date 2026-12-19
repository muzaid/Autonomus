"""Append-only audit trail."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from nexus.core.logging import redact, request_id_var
from nexus.core.security import payload_hash as compute_hash
from nexus.db.session import SessionLocal
from nexus.models import AuditLog

log = logging.getLogger("nexus.audit")


def record(
    db: Session,
    *,
    action: str,
    outcome: str,
    actor_type: str,
    actor_id: str | uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
    payload: Any = None,
    ip: str | None = None,
) -> AuditLog:
    """Record an audit event in the caller's transaction (committed together with the change)."""
    entry = AuditLog(
        workspace_id=workspace_id,
        actor_type=actor_type,
        actor_id=str(actor_id) if actor_id else None,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id else None,
        outcome=outcome,
        payload_hash=compute_hash(payload) if payload is not None else None,
        details=redact(details or {}),
        ip=ip,
        request_id=request_id_var.get(),
    )
    db.add(entry)
    log.info("audit", extra={"action": action, "outcome": outcome, "actor_type": actor_type})
    return entry


def record_independent(**kwargs: Any) -> None:
    """Record an audit event in its own transaction.

    Used for failures/denials where the request transaction is about to be rolled back.
    """
    db = SessionLocal()
    try:
        record(db, **kwargs)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("audit_write_failed", extra={"action": kwargs.get("action")})
        raise
    finally:
        db.close()
