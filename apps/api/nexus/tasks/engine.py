"""Durable task state machine.

Rules (from the build blueprint):
  * every transition is validated server-side and appends an immutable TaskEvent;
  * workers acquire expiring leases with an atomic conditional UPDATE; expired leases are recoverable;
  * retries are bounded and use exponential backoff with jitter;
  * results from a worker whose lease was lost (task cancelled / re-leased) are discarded;
  * `completed` is not `verified`.
"""

from __future__ import annotations

import logging
import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from nexus.core.config import get_settings
from nexus.core.errors import AppError
from nexus.db.base import utcnow
from nexus.models import Goal, Task, TaskDependency, TaskEvent, Workspace

log = logging.getLogger("nexus.tasks")

TRANSITIONS: dict[str, set[str]] = {
    "queued": {"planning", "running", "blocked", "cancelled"},
    "planning": {"planned", "failed", "blocked", "cancelled"},
    "planned": {"queued", "cancelled"},
    "running": {"awaiting_approval", "awaiting_node", "blocked", "retrying", "completed", "failed", "cancelled", "queued"},
    "awaiting_approval": {"queued", "running", "failed", "cancelled"},
    # Parked while a local node runs a leased job; re-queued when the result (or expiry) arrives.
    "awaiting_node": {"queued", "failed", "cancelled"},
    "blocked": {"queued", "cancelled"},
    "retrying": {"running", "cancelled", "queued"},
    "completed": {"verified", "failed"},
    "failed": {"queued", "cancelled"},
    "verified": set(),
    "cancelled": set(),
}
TERMINAL = {"verified", "cancelled"}
DONE = {"completed", "verified"}
ACTIVE = {"queued", "planning", "running", "awaiting_approval", "awaiting_node", "retrying"}


class InvalidTransition(AppError):
    status_code, code = 409, "invalid_transition"


def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def record_event(
    db: Session,
    task: Task,
    event_type: str,
    *,
    actor_type: str,
    actor_id: str | None = None,
    payload: dict[str, Any] | None = None,
    from_status: str | None = None,
    to_status: str | None = None,
) -> TaskEvent:
    ev = TaskEvent(
        task_id=task.id,
        event_type=event_type,
        from_status=from_status,
        to_status=to_status,
        actor_type=actor_type,
        actor_id=actor_id,
        payload=payload or {},
    )
    db.add(ev)
    return ev


def transition(
    db: Session,
    task: Task,
    to: str,
    *,
    actor_type: str,
    actor_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    frm = task.status
    if to not in TRANSITIONS.get(frm, set()):
        raise InvalidTransition(f"Task cannot move from {frm} to {to}", details={"from": frm, "to": to})
    task.status = to
    now = utcnow()
    if to == "running" and task.started_at is None:
        task.started_at = now
    if to in {"completed", "failed", "cancelled", "verified"}:
        task.finished_at = now
        task.lease_owner = None
        task.lease_expires_at = None
    if to in {"queued", "retrying", "blocked", "awaiting_approval", "awaiting_node"}:
        task.lease_owner = None
        task.lease_expires_at = None
    if to in {"cancelled", "failed"} and frm == "awaiting_node":
        from nexus.nodes.service import cancel_task_jobs

        cancel_task_jobs(db, task.id)  # revoke the lease a local node holds for this task
    record_event(
        db, task, "status_changed", actor_type=actor_type, actor_id=actor_id, payload=payload,
        from_status=frm, to_status=to,
    )


def create_task(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    title: str,
    kind: str,
    agent_name: str,
    agent_id: uuid.UUID | None,
    goal_id: uuid.UUID | None = None,
    description: str = "",
    input: dict[str, Any] | None = None,
    status: str = "queued",
    step_key: str | None = None,
    created_by: uuid.UUID | None = None,
    max_attempts: int = 3,
    idempotency_key: str | None = None,
    actor_type: str = "system",
    actor_id: str | None = None,
) -> Task:
    if idempotency_key:
        existing = db.scalar(
            select(Task).where(Task.workspace_id == workspace_id, Task.idempotency_key == idempotency_key)
        )
        if existing:
            return existing
    task = Task(
        workspace_id=workspace_id,
        goal_id=goal_id,
        title=title[:300],
        description=description,
        kind=kind,
        agent_name=agent_name,
        assigned_agent_id=agent_id,
        status=status,
        step_key=step_key,
        input=input or {},
        created_by_user_id=created_by,
        max_attempts=max_attempts,
        idempotency_key=idempotency_key,
    )
    db.add(task)
    db.flush()
    record_event(
        db, task, "created", actor_type=actor_type, actor_id=actor_id, to_status=status,
        payload={"kind": kind, "agent": agent_name},
    )
    return task


def dependencies_done(db: Session, task: Task) -> bool:
    deps = db.scalars(
        select(Task.status).join(TaskDependency, TaskDependency.depends_on_task_id == Task.id).where(
            TaskDependency.task_id == task.id
        )
    ).all()
    return all(s in DONE for s in deps)


def backoff_seconds(attempt: int, *, base: float = 2.0, cap: float = 300.0) -> float:
    """Exponential backoff with full jitter."""
    return random.uniform(0, min(cap, base * (2 ** max(0, attempt - 1))))


def _runnable_candidates(db: Session, now: datetime, limit: int) -> list[Task]:
    paused_goal = select(Goal.id).where(Goal.status.in_(("paused", "cancelled")))
    killed = select(Workspace.id).where(Workspace.paused_at.is_not(None))
    q = (
        select(Task)
        .where(
            or_(
                Task.status == "queued",
                and_(Task.status == "retrying", or_(Task.next_run_at.is_(None), Task.next_run_at <= now)),
                and_(Task.status == "running", Task.lease_expires_at.is_not(None), Task.lease_expires_at < now),
            ),
            or_(Task.goal_id.is_(None), Task.goal_id.not_in(paused_goal)),
            Task.workspace_id.not_in(killed),
        )
        .order_by(Task.priority, Task.created_at)
        .limit(limit)
    )
    return list(db.scalars(q))


def claim_next(db: Session, worker_id: str) -> Task | None:
    """Atomically lease one runnable task. Safe with concurrent workers on SQLite and PostgreSQL."""
    s = get_settings()
    now = utcnow()
    for cand in _runnable_candidates(db, now, 25):
        if not dependencies_done(db, cand):
            continue
        prev_status = cand.status
        prev_owner = cand.lease_owner
        expires = now + timedelta(seconds=s.task_lease_seconds)
        res = db.execute(
            update(Task)
            .where(
                Task.id == cand.id,
                Task.status == prev_status,
                (Task.lease_owner == prev_owner) if prev_owner else Task.lease_owner.is_(None),
            )
            .values(
                status="running", lease_owner=worker_id, lease_expires_at=expires,
                attempts=Task.attempts + 1, started_at=cand.started_at or now, next_run_at=None,
            )
            .execution_options(synchronize_session=False)
        )
        if res.rowcount != 1:
            continue  # another worker won the race
        db.refresh(cand)
        record_event(
            db, cand, "leased", actor_type="system", actor_id=worker_id, from_status=prev_status,
            to_status="running",
            payload={"attempt": cand.attempts, "recovered_expired_lease": prev_status == "running"},
        )
        db.commit()
        return cand
    return None


def holds_lease(db: Session, task: Task, worker_id: str) -> bool:
    db.flush()  # keep pending changes; refresh() would otherwise discard them
    db.refresh(task)
    return task.status == "running" and task.lease_owner == worker_id


def complete(db: Session, task: Task, output: dict[str, Any], *, worker_id: str) -> bool:
    if not holds_lease(db, task, worker_id):
        log.warning("discarding_result_lease_lost", extra={"task_id": str(task.id)})
        return False
    task.output = output
    task.error = None
    transition(db, task, "completed", actor_type="agent", actor_id=task.agent_name)
    return True


def fail(db: Session, task: Task, error: str, *, retryable: bool, worker_id: str) -> bool:
    if not holds_lease(db, task, worker_id):
        log.warning("discarding_failure_lease_lost", extra={"task_id": str(task.id)})
        return False
    task.error = error[:4000]
    if retryable and task.attempts < task.max_attempts:
        delay = backoff_seconds(task.attempts)
        task.next_run_at = utcnow() + timedelta(seconds=delay)
        transition(
            db, task, "retrying", actor_type="system", actor_id=worker_id,
            payload={"error": task.error, "attempt": task.attempts, "retry_in_seconds": round(delay, 1)},
        )
    else:
        transition(
            db, task, "failed", actor_type="system", actor_id=worker_id,
            payload={"error": task.error, "attempt": task.attempts, "retryable": retryable},
        )
    return True


def retry(db: Session, task: Task, *, user_id: uuid.UUID) -> None:
    if task.status not in {"failed", "blocked"}:
        raise InvalidTransition(f"Only failed or blocked tasks can be retried (task is {task.status})")
    task.attempts = 0
    task.error = None
    transition(db, task, "queued", actor_type="user", actor_id=str(user_id), payload={"manual_retry": True})


def cancel(db: Session, task: Task, *, actor_type: str, actor_id: str | None, reason: str = "") -> int:
    """Cancel a task and every non-terminal task that depends on it or descends from it."""
    count = 0
    stack = [task]
    seen: set[uuid.UUID] = set()
    while stack:
        t = stack.pop()
        if t.id in seen:
            continue
        seen.add(t.id)
        if "cancelled" in TRANSITIONS.get(t.status, set()):
            transition(db, t, "cancelled", actor_type=actor_type, actor_id=actor_id, payload={"reason": reason})
            count += 1
        dependents = db.scalars(
            select(Task).join(TaskDependency, TaskDependency.task_id == Task.id).where(
                TaskDependency.depends_on_task_id == t.id
            )
        )
        children = db.scalars(select(Task).where(Task.parent_task_id == t.id))
        stack.extend(list(dependents) + list(children))
    return count
