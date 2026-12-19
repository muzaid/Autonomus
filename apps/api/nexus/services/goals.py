"""Goal lifecycle: create -> plan -> (clarify) -> review -> run -> synthesize -> completed."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.agents.orchestrator import Plan
from nexus.agents.registry import get_spec, sync_agents
from nexus.core.errors import AppError
from nexus.models import Goal, Task, TaskDependency
from nexus.tasks import engine

GOAL_STATUSES = ("planning", "blocked", "planned", "running", "paused", "completed", "verified", "failed", "cancelled")


class GoalStateError(AppError):
    status_code, code = 409, "invalid_goal_state"


def _agent_ids(db: Session, workspace_id: uuid.UUID) -> dict[str, uuid.UUID]:
    return {name: a.id for name, a in sync_agents(db, workspace_id).items()}


def _queue_planning(db: Session, goal: Goal, *, actor_id: str | None) -> Task:
    ids = _agent_ids(db, goal.workspace_id)
    spec = get_spec("orchestrator")
    return engine.create_task(
        db, workspace_id=goal.workspace_id, goal_id=goal.id, title=f"Plan: {goal.title}", kind="plan",
        agent_name="orchestrator", agent_id=ids["orchestrator"], max_attempts=spec.max_attempts,
        actor_type="user", actor_id=actor_id,
    )


def create_goal(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    owner_id: uuid.UUID,
    title: str,
    objective: str,
    success_criteria: list[str],
    constraints: list[str],
    require_plan_review: bool,
    conversation_id: uuid.UUID | None = None,
) -> Goal:
    goal = Goal(
        workspace_id=workspace_id, owner_id=owner_id, title=title, objective=objective,
        success_criteria=success_criteria, constraints=constraints, require_plan_review=require_plan_review,
        status="planning", clarifications=[], conversation_id=conversation_id,
    )
    db.add(goal)
    db.flush()
    _queue_planning(db, goal, actor_id=str(owner_id))
    return goal


def goal_tasks(db: Session, goal_id: uuid.UUID) -> list[Task]:
    return list(db.scalars(select(Task).where(Task.goal_id == goal_id).order_by(Task.created_at)))


def apply_plan(db: Session, goal: Goal, plan: Plan, *, plan_task: Task) -> None:
    """Called by the worker when the orchestrator returns a validated plan."""
    goal.plan = plan.model_dump()
    if plan.clarifications_needed:
        goal.status = "blocked"
        goal.status_reason = "Waiting for answers to clarifying questions"
        return
    ids = _agent_ids(db, goal.workspace_id)
    by_key: dict[str, Task] = {}
    for step in plan.steps:
        spec = get_spec(step.agent)
        t = engine.create_task(
            db, workspace_id=goal.workspace_id, goal_id=goal.id, title=step.title, kind="execute",
            agent_name=step.agent, agent_id=ids[step.agent], status="planned", step_key=step.key,
            input={"instructions": step.instructions}, max_attempts=spec.max_attempts,
            idempotency_key=f"{plan_task.id}:{step.key}", actor_type="agent", actor_id="orchestrator",
        )
        t.parent_task_id = plan_task.id
        by_key[step.key] = t
        for dep in step.depends_on:
            db.add(TaskDependency(task_id=t.id, depends_on_task_id=by_key[dep].id))
    db.flush()
    goal.status = "planned"
    goal.status_reason = "Plan ready for review" if goal.require_plan_review else None
    if not goal.require_plan_review:
        start_goal(db, goal, actor_type="system", actor_id=None)


def start_goal(db: Session, goal: Goal, *, actor_type: str, actor_id: str | None) -> int:
    if goal.status != "planned":
        raise GoalStateError(f"Goal must be planned to start (it is {goal.status})")
    n = 0
    for t in goal_tasks(db, goal.id):
        if t.status == "planned":
            engine.transition(db, t, "queued", actor_type=actor_type, actor_id=actor_id)
            n += 1
    goal.status = "running"
    goal.status_reason = None
    return n


def pause_goal(db: Session, goal: Goal) -> None:
    if goal.status not in {"running", "planning", "planned"}:
        raise GoalStateError(f"Cannot pause a {goal.status} goal")
    goal.plan = {**(goal.plan or {}), "_paused_from": goal.status}
    goal.status = "paused"
    goal.status_reason = "Paused by user; running steps finish, no new steps start"


def resume_goal(db: Session, goal: Goal) -> None:
    if goal.status != "paused":
        raise GoalStateError("Goal is not paused")
    plan = dict(goal.plan or {})
    prev = plan.pop("_paused_from", "running")
    goal.plan = plan
    goal.status = prev
    goal.status_reason = None


def cancel_goal(db: Session, goal: Goal, *, user_id: uuid.UUID) -> int:
    if goal.status in {"completed", "verified", "cancelled"}:
        raise GoalStateError(f"Goal is already {goal.status}")
    n = 0
    for t in goal_tasks(db, goal.id):
        if "cancelled" in engine.TRANSITIONS.get(t.status, set()):
            engine.transition(db, t, "cancelled", actor_type="user", actor_id=str(user_id), payload={"reason": "goal cancelled"})
            n += 1
    goal.status = "cancelled"
    goal.status_reason = "Cancelled by user"
    return n


def answer_clarifications(db: Session, goal: Goal, answers: list[dict[str, str]], *, user_id: uuid.UUID) -> Task:
    if goal.status != "blocked":
        raise GoalStateError("Goal is not waiting for clarifications")
    goal.clarifications = list(goal.clarifications or []) + answers
    goal.status = "planning"
    goal.status_reason = None
    return _queue_planning(db, goal, actor_id=str(user_id))


def on_task_finished(db: Session, task: Task) -> None:
    """Advance the goal after any of its tasks reaches a final state."""
    if task.goal_id is None:
        return
    goal = db.get(Goal, task.goal_id)
    if goal is None or goal.status in {"cancelled", "verified"}:
        return
    if task.kind == "verify":
        out = task.output or {}
        if task.status == "completed" and out.get("verdict") == "pass":
            for t in goal_tasks(db, goal.id):
                if t.status == "completed":
                    engine.transition(db, t, "verified", actor_type="agent", actor_id="auditor")
            goal.status, goal.status_reason = "verified", None
        elif task.status == "completed":
            goal.status_reason = f"Verification failed: {out.get('summary', 'criteria not met')}"
        elif task.status == "failed":
            goal.status_reason = f"Verification could not run: {task.error}"
        return
    if goal.status == "completed":
        return
    if task.kind == "synthesize":
        if task.status == "completed":
            goal.final_report = task.output
            goal.status = "completed"
            goal.status_reason = "Auditor is verifying the results"
            ids = _agent_ids(db, goal.workspace_id)
            engine.create_task(
                db, workspace_id=goal.workspace_id, goal_id=goal.id, title=f"Verify: {goal.title}", kind="verify",
                agent_name="auditor", agent_id=ids["auditor"], idempotency_key=f"verify:{task.id}",
                actor_type="agent", actor_id="orchestrator",
            )
        elif task.status == "failed":
            goal.status, goal.status_reason = "failed", f"Final report failed: {task.error}"
        return
    if task.kind == "plan":
        if task.status == "failed":
            goal.status, goal.status_reason = "failed", f"Planning failed: {task.error}"
        return
    steps = [t for t in goal_tasks(db, goal.id) if t.kind == "execute"]
    if task.status == "failed":
        goal.status = "failed"
        goal.status_reason = f"Step '{task.title}' failed: {task.error}. Retry the step to continue."
        return
    if task.status == "cancelled":
        goal.status = "failed"
        goal.status_reason = f"Step '{task.title}' was cancelled, so the goal cannot finish. Cancel the goal or create a new one."
        return
    if steps and all(t.status in engine.DONE for t in steps):
        existing = [t for t in goal_tasks(db, goal.id) if t.kind == "synthesize" and t.status != "cancelled"]
        if not existing:
            ids = _agent_ids(db, goal.workspace_id)
            engine.create_task(
                db, workspace_id=goal.workspace_id, goal_id=goal.id, title=f"Final report: {goal.title}",
                kind="synthesize", agent_name="orchestrator", agent_id=ids["orchestrator"],
                idempotency_key=f"synth:{goal.id}:{len(steps)}", actor_type="agent", actor_id="orchestrator",
            )


def on_task_retried(db: Session, task: Task) -> None:
    goal = db.get(Goal, task.goal_id) if task.goal_id else None
    if goal and goal.status == "failed":
        goal.status = "planning" if task.kind == "plan" else "running"
        goal.status_reason = None


def goal_progress(tasks: list[Task]) -> dict[str, Any]:
    steps = [t for t in tasks if t.kind == "execute"]
    done = sum(1 for t in steps if t.status in engine.DONE)
    return {"steps_total": len(steps), "steps_done": done, "percent": round(100 * done / len(steps)) if steps else 0}
