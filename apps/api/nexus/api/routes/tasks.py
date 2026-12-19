from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from nexus.api.deps import DB, client_ip, require
from nexus.api.serializers import task_out
from nexus.core.errors import NotFound
from nexus.models import AgentExecution, Task, TaskEvent, ToolExecution
from nexus.schemas.common import Page
from nexus.schemas.work import AgentExecutionOut, TaskDetail, TaskEventOut, TaskOut, ToolExecutionOut
from nexus.services import audit, goals
from nexus.services.auth import Principal
from nexus.tasks import engine

router = APIRouter(prefix="/tasks", tags=["tasks"])
Read = Annotated[Principal, Depends(require("tasks:read"))]
Write = Annotated[Principal, Depends(require("tasks:write"))]


def _get(db, p: Principal, task_id: uuid.UUID) -> Task:
    t = db.scalar(select(Task).where(Task.id == task_id, Task.workspace_id == p.workspace_id))
    if t is None:
        raise NotFound("Task not found")
    return t


def _detail(db, t: Task) -> TaskDetail:
    events = db.scalars(select(TaskEvent).where(TaskEvent.task_id == t.id).order_by(TaskEvent.created_at))
    execs = db.scalars(select(AgentExecution).where(AgentExecution.task_id == t.id).order_by(AgentExecution.started_at))
    calls = db.scalars(select(ToolExecution).where(ToolExecution.task_id == t.id).order_by(ToolExecution.started_at))
    return TaskDetail(
        **task_out(db, t).model_dump(),
        events=[TaskEventOut.model_validate(e) for e in events],
        executions=[AgentExecutionOut.model_validate(x) for x in execs],
        tool_calls=[ToolExecutionOut.model_validate(c) for c in calls],
    )


@router.get("", response_model=Page[TaskOut], summary="Filter the task queue")
def list_tasks(
    db: DB, p: Read, status: str | None = None, agent: str | None = None, goal_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100, offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[TaskOut]:
    q = select(Task).where(Task.workspace_id == p.workspace_id)
    if status:
        q = q.where(Task.status.in_(status.split(",")))
    if agent:
        q = q.where(Task.agent_name == agent)
    if goal_id:
        q = q.where(Task.goal_id == goal_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(Task.created_at.desc()).limit(limit).offset(offset))
    return Page(items=[task_out(db, t) for t in rows], total=total, limit=limit, offset=offset)


@router.get("/{task_id}", response_model=TaskDetail, summary="Task detail with event timeline and executions")
def get_task(task_id: uuid.UUID, db: DB, p: Read) -> TaskDetail:
    return _detail(db, _get(db, p, task_id))


@router.post("/{task_id}/retry", response_model=TaskDetail)
def retry(task_id: uuid.UUID, request: Request, db: DB, p: Write) -> TaskDetail:
    t = _get(db, p, task_id)
    engine.retry(db, t, user_id=p.user_id)
    goals.on_task_retried(db, t)
    audit.record(db, action="task.retry", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="task", resource_id=t.id, ip=client_ip(request))
    return _detail(db, t)


@router.post("/{task_id}/cancel", response_model=TaskDetail)
def cancel(task_id: uuid.UUID, request: Request, db: DB, p: Write) -> TaskDetail:
    t = _get(db, p, task_id)
    if "cancelled" not in engine.TRANSITIONS.get(t.status, set()):
        raise engine.InvalidTransition(f"A {t.status} task cannot be cancelled")
    n = engine.cancel(db, t, actor_type="user", actor_id=str(p.user_id), reason="cancelled by user")
    goals.on_task_finished(db, t)
    audit.record(db, action="task.cancel", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="task", resource_id=t.id,
                 details={"cancelled": n}, ip=client_ip(request))
    return _detail(db, t)
