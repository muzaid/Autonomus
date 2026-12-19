"""Human approval decisions. Only authenticated users (never agents) reach these functions."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.core.errors import AppError, Forbidden, NotFound, Unauthorized
from nexus.core.security import constant_time_equals, utcnow, verify_password
from nexus.models import Approval, Task, User
from nexus.services import audit
from nexus.services.auth import Principal
from nexus.tasks import engine
from nexus.tools.registry import get_tool


class ApprovalStateError(AppError):
    status_code, code = 409, "approval_not_pending"


def get(db: Session, p: Principal, approval_id) -> Approval:
    ap = db.scalar(select(Approval).where(Approval.id == approval_id, Approval.workspace_id == p.workspace_id))
    if ap is None:
        raise NotFound("Approval not found")
    return ap


def _requeue(db: Session, ap: Approval, actor_id: str, why: str) -> None:
    task = db.get(Task, ap.task_id) if ap.task_id else None
    if task is not None and task.status == "awaiting_approval":
        # Waiting for a human is not a failed attempt: give back the attempt the resume lease will use.
        task.attempts = max(0, task.attempts - 1)
        engine.transition(db, task, "queued", actor_type="user" if actor_id != "system" else "system",
                          actor_id=actor_id, payload={"approval_id": str(ap.id), "decision": why})


def expire_stale(db: Session, workspace_id=None) -> int:
    q = select(Approval).where(Approval.status == "pending", Approval.expires_at <= utcnow())
    if workspace_id is not None:
        q = q.where(Approval.workspace_id == workspace_id)
    n = 0
    for ap in db.scalars(q):
        ap.status = "expired"
        ap.decided_at = utcnow()
        _requeue(db, ap, "system", "expired")
        audit.record(db, action="approval.expired", outcome="success", actor_type="system",
                     workspace_id=ap.workspace_id, resource_type="approval", resource_id=ap.id)
        n += 1
    return n


def invalidate(db: Session, ap: Approval, why: str) -> None:
    """Void a pending approval whose action can no longer run as described (e.g. its integration
    was turned off). The waiting task is woken so its agent is told."""
    ap.status = "invalidated"
    ap.decided_at = utcnow()
    ap.decision_note = why[:1000]
    _requeue(db, ap, "system", "invalidated")
    audit.record(db, action="approval.invalidated", outcome="success", actor_type="system",
                 workspace_id=ap.workspace_id, resource_type="approval", resource_id=ap.id, details={"reason": why})


def _check_pending(db: Session, ap: Approval) -> None:
    if ap.status == "pending" and engine.aware(ap.expires_at) <= utcnow():
        expire_stale(db, ap.workspace_id)
        db.flush()
    if ap.status != "pending":
        raise ApprovalStateError(f"This approval is {ap.status}")


def approve(db: Session, p: Principal, ap: Approval, *, payload_hash: str, note: str | None,
            password: str | None, ip: str | None) -> Approval:
    _check_pending(db, ap)
    # The reviewer must confirm the exact payload they were shown.
    if not constant_time_equals(payload_hash, ap.payload_hash):
        raise AppError("The action changed since you reviewed it; reload and review again",
                       code="payload_mismatch", status_code=409)
    spec = get_tool(ap.tool_name)
    missing = [perm for perm in (spec.required_permissions if spec else ()) if not p.has(perm)]
    if missing:
        raise Forbidden("You lack the permission this action needs", details={"missing": missing})
    if ap.step_up_required:
        user = db.get(User, p.user_id)
        if not password or not user or not user.password_hash or not verify_password(password, user.password_hash):
            audit.record_independent(action="approval.step_up", outcome="failure", actor_type="user",
                                     actor_id=p.user_id, workspace_id=p.workspace_id, resource_type="approval",
                                     resource_id=ap.id, ip=ip)
            raise Unauthorized("Re-enter your password to approve this high-impact action", code="reauth_failed")
    ap.status, ap.approver_id, ap.decided_at, ap.decision_note = "approved", p.user_id, utcnow(), (note or None)
    _requeue(db, ap, str(p.user_id), "approved")
    audit.record(db, action="approval.approved", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="approval", resource_id=ap.id, payload=ap.payload,
                 details={"tool": ap.tool_name, "tier": ap.risk_tier, "step_up": ap.step_up_required}, ip=ip)
    return ap


def reject(db: Session, p: Principal, ap: Approval, *, note: str | None, ip: str | None) -> Approval:
    _check_pending(db, ap)
    ap.status, ap.approver_id, ap.decided_at, ap.decision_note = "rejected", p.user_id, utcnow(), (note or None)
    _requeue(db, ap, str(p.user_id), "rejected")
    audit.record(db, action="approval.rejected", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="approval", resource_id=ap.id,
                 details={"tool": ap.tool_name, "note": (note or "")[:500]}, ip=ip)
    return ap
