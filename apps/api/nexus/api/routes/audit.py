from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from nexus.api.deps import DB, require
from nexus.models import AuditLog
from nexus.schemas.common import AuditLogOut, Page
from nexus.services.auth import Principal

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("/events", response_model=Page[AuditLogOut])
def list_events(
    db: DB,
    principal: Annotated[Principal, Depends(require("audit:read"))],
    action: str | None = None,
    outcome: str | None = None,
    actor_id: str | None = None,
    since: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[AuditLogOut]:
    q = select(AuditLog).where(AuditLog.workspace_id == principal.workspace_id)
    if action:
        q = q.where(AuditLog.action.startswith(action))
    if outcome:
        q = q.where(AuditLog.outcome == outcome)
    if actor_id:
        q = q.where(AuditLog.actor_id == actor_id)
    if since:
        q = q.where(AuditLog.created_at >= since)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset))
    return Page(items=[AuditLogOut.model_validate(r) for r in rows], total=total, limit=limit, offset=offset)
