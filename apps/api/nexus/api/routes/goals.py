from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from nexus.api.deps import DB, client_ip, require, limit
from nexus.api.serializers import task_out
from nexus.core.errors import NotFound
from nexus.models import Goal
from nexus.schemas.common import Page
from nexus.schemas.work import ClarifyRequest, GoalCreate, GoalDetail, GoalOut
from nexus.services import audit, goals
from nexus.services.auth import Principal
from nexus.services.chat import get_conversation

router = APIRouter(prefix="/goals", tags=["goals"])
Read = Annotated[Principal, Depends(require("goals:read"))]
Write = Annotated[Principal, Depends(require("goals:write"))]


def _get(db, p: Principal, goal_id: uuid.UUID) -> Goal:
    g = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.workspace_id == p.workspace_id))
    if g is None:
        raise NotFound("Goal not found")
    return g


def _out(db, g: Goal, *, detail: bool = False):
    tasks = goals.goal_tasks(db, g.id)
    base = GoalOut.model_validate(g).model_copy(update={"progress": goals.goal_progress(tasks)})
    if not detail:
        return base
    return GoalDetail(**base.model_dump(), tasks=[task_out(db, t) for t in tasks])


def _audit(db, p: Principal, request: Request, action: str, g: Goal, **details):
    audit.record(
        db, action=action, outcome="success", actor_type="user", actor_id=p.user_id, workspace_id=p.workspace_id,
        resource_type="goal", resource_id=g.id, details=details, ip=client_ip(request),
    )


@router.post("", response_model=GoalDetail, status_code=201, summary="Create a goal and start planning", dependencies=[Depends(limit("goals", 30))])
def create(body: GoalCreate, request: Request, db: DB, p: Write) -> GoalDetail:
    if body.conversation_id:
        get_conversation(db, workspace_id=p.workspace_id, user_id=p.user_id, conversation_id=body.conversation_id)
    g = goals.create_goal(
        db, workspace_id=p.workspace_id, owner_id=p.user_id, title=body.title, objective=body.objective,
        success_criteria=body.success_criteria, constraints=body.constraints,
        require_plan_review=body.require_plan_review, conversation_id=body.conversation_id,
    )
    _audit(db, p, request, "goal.create", g)
    return _out(db, g, detail=True)


@router.get("", response_model=Page[GoalOut])
def list_goals(
    db: DB, p: Read, status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[GoalOut]:
    q = select(Goal).where(Goal.workspace_id == p.workspace_id)
    if status:
        q = q.where(Goal.status == status)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(Goal.created_at.desc()).limit(limit).offset(offset))
    return Page(items=[_out(db, g) for g in rows], total=total, limit=limit, offset=offset)


@router.get("/{goal_id}", response_model=GoalDetail)
def get_goal(goal_id: uuid.UUID, db: DB, p: Read) -> GoalDetail:
    return _out(db, _get(db, p, goal_id), detail=True)


@router.post("/{goal_id}/start", response_model=GoalDetail, summary="Approve the plan and start execution")
def start(goal_id: uuid.UUID, request: Request, db: DB, p: Write) -> GoalDetail:
    g = _get(db, p, goal_id)
    n = goals.start_goal(db, g, actor_type="user", actor_id=str(p.user_id))
    _audit(db, p, request, "goal.start", g, tasks_queued=n)
    return _out(db, g, detail=True)


@router.post("/{goal_id}/pause", response_model=GoalDetail)
def pause(goal_id: uuid.UUID, request: Request, db: DB, p: Write) -> GoalDetail:
    g = _get(db, p, goal_id)
    goals.pause_goal(db, g)
    _audit(db, p, request, "goal.pause", g)
    return _out(db, g, detail=True)


@router.post("/{goal_id}/resume", response_model=GoalDetail)
def resume(goal_id: uuid.UUID, request: Request, db: DB, p: Write) -> GoalDetail:
    g = _get(db, p, goal_id)
    goals.resume_goal(db, g)
    _audit(db, p, request, "goal.resume", g)
    return _out(db, g, detail=True)


@router.post("/{goal_id}/cancel", response_model=GoalDetail)
def cancel(goal_id: uuid.UUID, request: Request, db: DB, p: Write) -> GoalDetail:
    g = _get(db, p, goal_id)
    n = goals.cancel_goal(db, g, user_id=p.user_id)
    _audit(db, p, request, "goal.cancel", g, tasks_cancelled=n)
    return _out(db, g, detail=True)


@router.post("/{goal_id}/clarify", response_model=GoalDetail, summary="Answer the orchestrator's questions and re-plan", dependencies=[Depends(limit("goals", 30))])
def clarify(goal_id: uuid.UUID, body: ClarifyRequest, request: Request, db: DB, p: Write) -> GoalDetail:
    g = _get(db, p, goal_id)
    goals.answer_clarifications(db, g, [a.model_dump() for a in body.answers], user_id=p.user_id)
    _audit(db, p, request, "goal.clarify", g, answers=len(body.answers))
    return _out(db, g, detail=True)
