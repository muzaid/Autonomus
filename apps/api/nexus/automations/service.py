"""Automations: goal templates that the worker starts on a schedule.

Rules:
- A run creates an ordinary goal owned by the automation's owner, through the same goal service as
  the UI, so planning, plan review, approvals and the policy gate all apply unchanged.
- The owner's account and `goals:write` permission are checked again at every run. If they no longer
  hold, the automation is paused with the reason instead of running.
- Only the owner can change what an automation does or run it now; anyone with `workspace:manage`
  can pause or delete it.
- A run is skipped (and recorded) while the previous run's goal is still in progress, or while the
  workspace kill switch is on. Missed runs are not replayed: after downtime it runs once, then
  continues on schedule.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nexus.automations import schedule as sched
from nexus.core.errors import AppError, Forbidden, NotFound
from nexus.db.base import utcnow
from nexus.models import Automation, AutomationRun, Goal, User, Workspace
from nexus.services import audit, goals
from nexus.services.rbac import role_permission_codes

log = logging.getLogger("nexus.automations")

ACTIVE_GOAL = {"planning", "blocked", "planned", "running", "paused"}
MAX_PER_WORKSPACE = 50


class AutomationInvalid(AppError):
    status_code, code = 422, "automation_invalid"


def get(db: Session, workspace_id: uuid.UUID, automation_id: uuid.UUID) -> Automation:
    a = db.scalar(select(Automation).where(Automation.id == automation_id, Automation.workspace_id == workspace_id))
    if a is None:
        raise NotFound("Automation not found")
    return a


def _schedule(raw: dict[str, Any]) -> dict[str, Any]:
    try:
        return sched.parse(raw).model_dump()
    except ValueError as exc:
        raise AutomationInvalid(f"Invalid schedule: {exc}") from exc


def _require_owner(a: Automation, user_id: uuid.UUID) -> None:
    if a.owner_id != user_id:
        raise Forbidden("Only the person who created this automation can change what it does or run it")


def _record(db: Session, a: Automation, *, trigger: str, status: str, detail: str | None,
            goal: Goal | None = None, scheduled_for: datetime | None = None) -> AutomationRun:
    run = AutomationRun(automation_id=a.id, workspace_id=a.workspace_id, goal_id=goal.id if goal else None,
                        trigger=trigger, status=status, detail=(detail or None) and detail[:500],
                        scheduled_for=scheduled_for)
    db.add(run)
    audit.record(db, action=f"automation.run_{status}", outcome="success" if status == "started" else "failure",
                 actor_type="system" if trigger == "schedule" else "user", actor_id="scheduler" if trigger == "schedule"
                 else a.owner_id, workspace_id=a.workspace_id, resource_type="automation", resource_id=a.id,
                 details={"trigger": trigger, "goal_id": str(goal.id) if goal else None, "detail": detail})
    return run


def create(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, data: dict[str, Any]) -> Automation:
    count = db.scalar(select(func.count()).select_from(Automation).where(Automation.workspace_id == workspace_id))
    if count >= MAX_PER_WORKSPACE:
        raise AutomationInvalid(f"A workspace can have at most {MAX_PER_WORKSPACE} automations")
    a = Automation(workspace_id=workspace_id, owner_id=user_id, name=data["name"], objective=data["objective"],
                   success_criteria=data.get("success_criteria", []), constraints=data.get("constraints", []),
                   require_plan_review=data.get("require_plan_review", True),
                   schedule=_schedule(data["schedule"]), enabled=True, run_count=0)
    a.next_run_at = sched.next_after(a.schedule, utcnow())
    db.add(a)
    db.flush()
    audit.record(db, action="automation.created", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=workspace_id, resource_type="automation", resource_id=a.id,
                 details={"name": a.name, "schedule": a.schedule})
    return a


def update_definition(db: Session, a: Automation, *, user_id: uuid.UUID, data: dict[str, Any]) -> Automation:
    _require_owner(a, user_id)
    for field in ("name", "objective", "success_criteria", "constraints", "require_plan_review"):
        if field in data and data[field] is not None:
            setattr(a, field, data[field])
    if data.get("schedule") is not None:
        a.schedule = _schedule(data["schedule"])
        if a.enabled:
            a.next_run_at = sched.next_after(a.schedule, utcnow())
    audit.record(db, action="automation.updated", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=a.workspace_id, resource_type="automation", resource_id=a.id,
                 details={"fields": sorted(k for k, v in data.items() if v is not None)})
    return a


def set_enabled(db: Session, a: Automation, *, user_id: uuid.UUID, enabled: bool, can_manage: bool,
                reason: str | None = None) -> Automation:
    if enabled:
        _require_owner(a, user_id)  # resuming makes it run as its owner again
        a.enabled, a.paused_reason = True, None
        a.next_run_at = sched.next_after(a.schedule, utcnow())
    else:
        if a.owner_id != user_id and not can_manage:
            raise Forbidden("Only the creator or a workspace admin can pause this automation")
        a.enabled, a.next_run_at = False, None
        a.paused_reason = (reason or ("Paused by its creator" if a.owner_id == user_id else "Paused by an admin"))[:500]
    audit.record(db, action="automation.resumed" if enabled else "automation.paused", outcome="success",
                 actor_type="user", actor_id=user_id, workspace_id=a.workspace_id, resource_type="automation",
                 resource_id=a.id, details={"reason": a.paused_reason})
    return a


def delete(db: Session, a: Automation, *, user_id: uuid.UUID, can_manage: bool) -> None:
    if a.owner_id != user_id and not can_manage:
        raise Forbidden("Only the creator or a workspace admin can delete this automation")
    audit.record(db, action="automation.deleted", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=a.workspace_id, resource_type="automation", resource_id=a.id, details={"name": a.name})
    db.delete(a)  # its runs go with it; goals it started stay (automation_id becomes NULL)


def _blocker(db: Session, a: Automation) -> tuple[str, str] | None:
    """(status, reason) when this run must not start a goal, else None."""
    ws = db.get(Workspace, a.workspace_id)
    if ws is None or ws.paused_at is not None:
        return "skipped", "The workspace kill switch is on"
    owner = db.get(User, a.owner_id)
    if owner is None or owner.status != "active" or owner.workspace_id != a.workspace_id:
        return "failed", "The automation's owner account is no longer active"
    if "goals:write" not in role_permission_codes(owner.role):
        return "failed", "The automation's owner can no longer create goals"
    running = db.scalar(select(Goal).where(Goal.automation_id == a.id, Goal.status.in_(ACTIVE_GOAL))
                        .order_by(Goal.created_at.desc()).limit(1))
    if running is not None:
        return "skipped", f"The previous run is still {running.status.replace('_', ' ')}"
    return None


def _start(db: Session, a: Automation, *, trigger: str, scheduled_for: datetime | None) -> AutomationRun:
    blocked = _blocker(db, a)
    if blocked:
        status, reason = blocked
        if status == "failed":  # it can't run as anyone else: stop until the owner sorts it out
            a.enabled, a.next_run_at, a.paused_reason = False, None, f"Paused automatically: {reason}"
        return _record(db, a, trigger=trigger, status=status, detail=reason, scheduled_for=scheduled_for)
    stamp = (scheduled_for or utcnow()).strftime("%Y-%m-%d %H:%M UTC")
    goal = goals.create_goal(db, workspace_id=a.workspace_id, owner_id=a.owner_id, title=f"{a.name} ({stamp})"[:300],
                             objective=a.objective, success_criteria=list(a.success_criteria or []),
                             constraints=list(a.constraints or []), require_plan_review=a.require_plan_review)
    goal.automation_id = a.id
    a.run_count = (a.run_count or 0) + 1
    a.last_run_at = utcnow()
    audit.record(db, action="goal.create", outcome="success", actor_type="system" if trigger == "schedule" else "user",
                 actor_id="scheduler" if trigger == "schedule" else a.owner_id, workspace_id=a.workspace_id,
                 resource_type="goal", resource_id=goal.id, details={"automation_id": str(a.id)})
    return _record(db, a, trigger=trigger, status="started", detail=None, goal=goal, scheduled_for=scheduled_for)


def run_now(db: Session, a: Automation, *, user_id: uuid.UUID) -> AutomationRun:
    """Start a run immediately. A skipped or failed run is recorded and returned, not raised, so the
    record survives (the caller shows its reason)."""
    _require_owner(a, user_id)
    return _start(db, a, trigger="manual", scheduled_for=None)


def fire_due(db: Session, now: datetime | None = None) -> int:
    """Start every enabled automation whose time has come. Safe with several workers: each due run
    is claimed with a conditional update, so exactly one worker starts it."""
    now = now or utcnow()
    due = db.execute(select(Automation.id, Automation.next_run_at)
                     .where(Automation.enabled.is_(True), Automation.next_run_at <= now)
                     .order_by(Automation.next_run_at).limit(50)).all()
    started = 0
    for aid, scheduled in due:
        a = db.get(Automation, aid)
        if a is None:
            continue
        nxt = sched.next_after(a.schedule, now)  # no catch-up: the next run is after now
        claimed = db.execute(update(Automation).where(Automation.id == aid, Automation.next_run_at == scheduled,
                                                      Automation.enabled.is_(True))
                             .values(next_run_at=nxt).execution_options(synchronize_session=False)).rowcount
        if claimed != 1:
            continue  # another worker took it
        db.refresh(a)
        try:
            with db.begin_nested():
                _start(db, a, trigger="schedule", scheduled_for=scheduled)
            started += 1
        except Exception as exc:  # one broken automation must not stop the others
            log.exception("automation_run_failed", extra={"automation_id": str(aid)})
            _record(db, a, trigger="schedule", status="failed", detail=f"Could not start: {type(exc).__name__}",
                    scheduled_for=scheduled)
    return started


def view(db: Session, a: Automation, *, viewer_id: uuid.UUID, can_manage: bool, runs: int = 0) -> dict[str, Any]:
    owner = db.get(User, a.owner_id)
    out = {
        "id": str(a.id), "name": a.name, "objective": a.objective, "success_criteria": a.success_criteria,
        "constraints": a.constraints, "require_plan_review": a.require_plan_review, "schedule": a.schedule,
        "schedule_text": sched.describe(a.schedule), "enabled": a.enabled, "paused_reason": a.paused_reason,
        "next_run_at": a.next_run_at, "last_run_at": a.last_run_at, "run_count": a.run_count,
        "owner": {"id": str(a.owner_id), "display_name": owner.display_name if owner else None},
        "can_edit": a.owner_id == viewer_id, "can_pause": a.owner_id == viewer_id or can_manage,
        "created_at": a.created_at, "updated_at": a.updated_at,
    }
    if runs:
        rows = db.scalars(select(AutomationRun).where(AutomationRun.automation_id == a.id)
                          .order_by(AutomationRun.created_at.desc()).limit(runs))
        out["runs"] = [{"id": str(r.id), "trigger": r.trigger, "status": r.status, "detail": r.detail,
                        "goal_id": str(r.goal_id) if r.goal_id else None, "scheduled_for": r.scheduled_for,
                        "created_at": r.created_at} for r in rows]
    return out
