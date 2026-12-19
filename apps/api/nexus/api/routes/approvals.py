from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from nexus.api.deps import DB, client_ip, require
from nexus.db.base import utcnow
from nexus.models import Approval, Goal, Task, User, Workspace
from nexus.schemas.common import Page
from nexus.services import approvals as svc
from nexus.services import audit
from nexus.services.auth import Principal
from nexus.tools.registry import TOOLS

router = APIRouter(tags=["approvals"])
Read = Annotated[Principal, Depends(require("approvals:read"))]
Decide = Annotated[Principal, Depends(require("approvals:decide"))]


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    task_id: uuid.UUID | None
    goal_id: uuid.UUID | None = None
    goal_title: str | None = None
    task_title: str | None = None
    tool_name: str
    tool_version: str
    action_summary: str
    reason: str
    consequences: str
    payload: dict[str, Any]
    payload_hash: str
    risk_tier: str
    requested_by_agent: str
    status: str
    step_up_required: bool
    approver_id: uuid.UUID | None
    approver_name: str | None = None
    decision_note: str | None
    expires_at: datetime
    decided_at: datetime | None
    created_at: datetime


class ApproveBody(BaseModel):
    payload_hash: str = Field(min_length=64, max_length=64, description="Hash of the exact payload you reviewed")
    note: str | None = Field(default=None, max_length=2000)
    password: str | None = Field(default=None, max_length=256, description="Required for T3 (step-up) approvals")


class RejectBody(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


def _out(db, ap: Approval) -> ApprovalOut:
    o = ApprovalOut.model_validate(ap)
    task = db.get(Task, ap.task_id) if ap.task_id else None
    goal = db.get(Goal, task.goal_id) if task and task.goal_id else None
    approver = db.get(User, ap.approver_id) if ap.approver_id else None
    return o.model_copy(update={
        "task_title": task.title if task else None, "goal_id": goal.id if goal else None,
        "goal_title": goal.title if goal else None, "approver_name": approver.display_name if approver else None,
    })


@router.get("/approvals", response_model=Page[ApprovalOut])
def list_approvals(
    db: DB, p: Read, status: str | None = "pending",
    limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[ApprovalOut]:
    svc.expire_stale(db, p.workspace_id)
    q = select(Approval).where(Approval.workspace_id == p.workspace_id)
    if status and status != "all":
        q = q.where(Approval.status.in_(status.split(",")))
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(Approval.created_at.desc()).limit(limit).offset(offset))
    return Page(items=[_out(db, a) for a in rows], total=total, limit=limit, offset=offset)


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
def get_approval(approval_id: uuid.UUID, db: DB, p: Read) -> ApprovalOut:
    return _out(db, svc.get(db, p, approval_id))


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalOut,
             summary="Approve the exact payload (payload_hash must match what was reviewed)")
def approve(approval_id: uuid.UUID, body: ApproveBody, request: Request, db: DB, p: Decide) -> ApprovalOut:
    ap = svc.approve(db, p, svc.get(db, p, approval_id), payload_hash=body.payload_hash, note=body.note,
                     password=body.password, ip=client_ip(request))
    return _out(db, ap)


@router.post("/approvals/{approval_id}/reject", response_model=ApprovalOut)
def reject(approval_id: uuid.UUID, body: RejectBody, request: Request, db: DB, p: Decide) -> ApprovalOut:
    return _out(db, svc.reject(db, p, svc.get(db, p, approval_id), note=body.note, ip=client_ip(request)))


@router.get("/tools", tags=["tools"], summary="The tool registry: every tool agents can request")
def list_tools(db: DB, p: Annotated[Principal, Depends(require("agents:read"))]) -> list[dict[str, Any]]:
    from nexus.agents.registry import AGENTS
    from nexus.integrations.service import tool_problem

    out = []
    for spec in TOOLS.values():
        d = spec.describe()
        d["agents"] = [a.name for a in AGENTS.values() if spec.name in a.allowed_tools]
        if spec.integration:
            problem = tool_problem(db, p.workspace_id, spec, None)
            d["configured"], d["unavailable_reason"] = problem is None, problem
        out.append(d)
    return out


class KillSwitchBody(BaseModel):
    active: bool
    reason: str | None = Field(default=None, max_length=500)


@router.get("/system/kill-switch", tags=["system"])
def kill_switch_status(db: DB, p: Annotated[Principal, Depends(require("agents:read"))]) -> dict[str, Any]:
    ws = db.get(Workspace, p.workspace_id)
    return {"active": ws.paused_at is not None, "since": ws.paused_at, "reason": ws.paused_reason}


@router.post("/system/kill-switch", tags=["system"], summary="Pause or resume all agent activity")
def set_kill_switch(body: KillSwitchBody, request: Request, db: DB,
                    p: Annotated[Principal, Depends(require("system:kill_switch"))]) -> dict[str, Any]:
    ws = db.get(Workspace, p.workspace_id)
    if body.active:
        ws.paused_at, ws.paused_reason = ws.paused_at or utcnow(), body.reason or "Paused by an administrator"
        from nexus.nodes.service import cancel_workspace_jobs

        cancel_workspace_jobs(db, ws.id, "Kill switch activated: local node leases revoked")
    else:
        ws.paused_at, ws.paused_reason = None, None
    audit.record(db, action="system.kill_switch", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="workspace", resource_id=ws.id,
                 details={"active": body.active, "reason": body.reason}, ip=client_ip(request))
    return {"active": ws.paused_at is not None, "since": ws.paused_at, "reason": ws.paused_reason}
