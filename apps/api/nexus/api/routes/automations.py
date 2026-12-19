"""Automations: scheduled goals. Every run is an ordinary goal owned by the automation's creator."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from nexus.api.deps import DB, limit, require
from nexus.automations import service as svc
from nexus.models import Automation
from nexus.services.auth import Principal

router = APIRouter(prefix="/automations", tags=["automations"])

Read = Annotated[Principal, Depends(require("goals:read"))]
Write = Annotated[Principal, Depends(require("goals:write"))]


class AutomationIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    objective: str = Field(min_length=1, max_length=20000)
    success_criteria: list[str] = Field(default_factory=list, max_length=20)
    constraints: list[str] = Field(default_factory=list, max_length=20)
    require_plan_review: bool = True
    schedule: dict[str, Any]


class AutomationPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    objective: str | None = Field(default=None, min_length=1, max_length=20000)
    success_criteria: list[str] | None = Field(default=None, max_length=20)
    constraints: list[str] | None = Field(default=None, max_length=20)
    require_plan_review: bool | None = None
    schedule: dict[str, Any] | None = None


class PauseBody(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


def _view(db, a: Automation, p: Principal, runs: int = 0) -> dict[str, Any]:
    return svc.view(db, a, viewer_id=p.user_id, can_manage=p.has("workspace:manage"), runs=runs)


@router.get("", summary="Automations in this workspace")
def list_automations(db: DB, p: Read) -> list[dict[str, Any]]:
    rows = db.scalars(select(Automation).where(Automation.workspace_id == p.workspace_id)
                      .order_by(Automation.created_at.desc()))
    return [_view(db, a, p) for a in rows]


@router.post("", status_code=201, summary="Create an automation (runs as you, on its schedule)",
             dependencies=[Depends(limit("automations", 30))])
def create(body: AutomationIn, db: DB, p: Write) -> dict[str, Any]:
    a = svc.create(db, workspace_id=p.workspace_id, user_id=p.user_id, data=body.model_dump())
    return _view(db, a, p, runs=20)


@router.get("/{automation_id}", summary="One automation with its recent runs")
def get_automation(automation_id: uuid.UUID, db: DB, p: Read) -> dict[str, Any]:
    return _view(db, svc.get(db, p.workspace_id, automation_id), p, runs=50)


@router.patch("/{automation_id}", summary="Change what it does or when (creator only)")
def patch(automation_id: uuid.UUID, body: AutomationPatch, db: DB, p: Write) -> dict[str, Any]:
    a = svc.update_definition(db, svc.get(db, p.workspace_id, automation_id), user_id=p.user_id,
                              data=body.model_dump(exclude_unset=True))
    return _view(db, a, p, runs=20)


@router.post("/{automation_id}/pause", summary="Stop scheduled runs (creator or workspace admin)")
def pause(automation_id: uuid.UUID, body: PauseBody, db: DB, p: Write) -> dict[str, Any]:
    a = svc.set_enabled(db, svc.get(db, p.workspace_id, automation_id), user_id=p.user_id, enabled=False,
                        can_manage=p.has("workspace:manage"), reason=body.reason)
    return _view(db, a, p, runs=20)


@router.post("/{automation_id}/resume", summary="Resume scheduled runs (creator only)")
def resume(automation_id: uuid.UUID, db: DB, p: Write) -> dict[str, Any]:
    a = svc.set_enabled(db, svc.get(db, p.workspace_id, automation_id), user_id=p.user_id, enabled=True,
                        can_manage=p.has("workspace:manage"))
    return _view(db, a, p, runs=20)


@router.post("/{automation_id}/run", summary="Run now (creator only); a skipped run says why",
             dependencies=[Depends(limit("goals", 30))])
def run_now(automation_id: uuid.UUID, db: DB, p: Write) -> dict[str, Any]:
    a = svc.get(db, p.workspace_id, automation_id)
    run = svc.run_now(db, a, user_id=p.user_id)
    db.flush()
    return {"run": {"id": str(run.id), "status": run.status, "detail": run.detail,
                    "goal_id": str(run.goal_id) if run.goal_id else None},
            "automation": _view(db, a, p, runs=20)}


@router.delete("/{automation_id}", status_code=204, summary="Delete (goals it started are kept)")
def delete(automation_id: uuid.UUID, db: DB, p: Write) -> Response:
    svc.delete(db, svc.get(db, p.workspace_id, automation_id), user_id=p.user_id,
               can_manage=p.has("workspace:manage"))
    return Response(status_code=204)
