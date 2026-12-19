from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select

from nexus.agents.registry import AGENTS, sync_agents
from nexus.api.deps import DB, client_ip, require
from nexus.core.errors import NotFound
from nexus.db.base import utcnow
from nexus.models import Agent, AgentExecution, JobLease, LocalNode, Task
from nexus.schemas.work import AgentExecutionOut, AgentOut, AgentUpdate
from nexus.services import audit
from nexus.services.auth import Principal
from nexus.tasks import engine

router = APIRouter(prefix="/agents", tags=["agents"])
Read = Annotated[Principal, Depends(require("agents:read"))]
Manage = Annotated[Principal, Depends(require("agents:manage"))]


def _stats(db, agent: Agent) -> dict[str, Any]:
    rows = db.execute(
        select(AgentExecution.status, func.count(), func.sum(AgentExecution.input_tokens), func.sum(AgentExecution.output_tokens))
        .where(AgentExecution.agent_id == agent.id)
        .group_by(AgentExecution.status)
    ).all()
    by = {r[0]: r[1] for r in rows}
    total = sum(by.values())
    return {
        "executions": total,
        "succeeded": by.get("succeeded", 0),
        "failed": by.get("failed", 0),
        "success_rate": round(by.get("succeeded", 0) / total, 3) if total else None,
        "input_tokens": int(sum(r[2] or 0 for r in rows)),
        "output_tokens": int(sum(r[3] or 0 for r in rows)),
    }


def _current(db, agent: Agent) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(Task).where(Task.assigned_agent_id == agent.id, Task.status.in_(tuple(engine.ACTIVE))).order_by(Task.created_at)
    )
    return [{"id": str(t.id), "title": t.title, "status": t.status, "goal_id": str(t.goal_id) if t.goal_id else None} for t in rows]


def _out(db, a: Agent) -> AgentOut:
    spec = AGENTS[a.name]
    return AgentOut(
        id=a.id, name=a.name, display_name=a.display_name, type=a.type, description=a.description,
        responsibilities=spec.responsibilities, placement=a.placement, capabilities=a.capabilities,
        allowed_tools=a.allowed_tools, assignable=spec.assignable, status=a.status if a.enabled else "disabled",
        enabled=a.enabled, model_settings=a.model_config_, limits=a.limits, output_schema=spec.output_schema,
        last_heartbeat_at=a.last_heartbeat_at, current_tasks=_current(db, a), stats=_stats(db, a),
    )


def _agents(db, p: Principal) -> list[Agent]:
    rows = sync_agents(db, p.workspace_id)
    return [rows[n] for n in AGENTS if n in rows]


@router.get("", response_model=list[AgentOut], summary="Agents with live status and capabilities")
def list_agents(db: DB, p: Read) -> list[AgentOut]:
    return [_out(db, a) for a in _agents(db, p)]


@router.get("/map", summary="Agent graph: nodes and edges built from live task and tool data")
def agent_map(db: DB, p: Read, hours: int = 24) -> dict[str, Any]:
    """Nodes are real agents/gateways/nodes. Structural edges show the only permitted paths; live
    edges come from tasks and tool executions in the window (no simulated activity)."""
    from nexus.models import ToolExecution, Workspace
    from nexus.tools.registry import TOOLS

    agents = _agents(db, p)
    by_id = {a.id: a for a in agents}
    ws = db.get(Workspace, p.workspace_id)
    nodes: list[dict[str, Any]] = [
        {"id": "user", "type": "user", "label": "You", "placement": "cloud", "status": "online"},
    ]
    for a in agents:
        cur = _current(db, a)
        spec = AGENTS[a.name]
        nodes.append({
            "id": a.name, "type": a.type, "label": a.display_name, "placement": a.placement,
            "status": a.status if a.enabled else "disabled", "workload": len(cur),
            "current_task": cur[0] if cur else None, "tools": list(spec.allowed_tools),
            "last_heartbeat_at": a.last_heartbeat_at.isoformat() if a.last_heartbeat_at else None,
            "stats": _stats(db, a),
        })
    nodes.append({"id": "tool_gateway", "type": "gateway", "label": "Tool Gateway", "placement": "cloud",
                  "status": "paused" if ws.paused_at else "online", "tools": sorted(TOOLS)})
    from nexus.nodes.service import is_online

    local_nodes = list(db.scalars(select(LocalNode).where(LocalNode.workspace_id == p.workspace_id,
                                                          LocalNode.status.in_(("pending", "active", "paused", "quarantined")))))
    for n in local_nodes:
        open_jobs = db.scalar(select(func.count()).select_from(JobLease).where(
            JobLease.node_id == n.id, JobLease.status.in_(("queued", "leased"))))
        status = n.status if n.status != "active" else ("online" if is_online(n) else "offline")
        nodes.append({"id": f"node:{n.id}", "type": "local_node", "label": n.name, "placement": "local", "status": status,
                      "workload": open_jobs, "capabilities": n.capabilities or [],
                      "roots": [r["name"] for r in n.allowed_paths or []], "fingerprint": n.fingerprint,
                      "last_heartbeat_at": n.last_seen_at.isoformat() if n.last_seen_at else None})

    edges: list[dict[str, Any]] = [
        {"source": "user", "target": "orchestrator", "kind": "goal", "structural": True},
        {"source": "security_policy", "target": "tool_gateway", "kind": "authorized_execution", "structural": True},
        {"source": "auditor", "target": "orchestrator", "kind": "verification", "structural": True},
    ] + [{"source": "tool_gateway", "target": f"node:{n.id}", "kind": "leased_job", "structural": True}
         for n in local_nodes if n.status in ("active", "paused")]
    for a in agents:
        if AGENTS[a.name].assignable:
            edges.append({"source": "orchestrator", "target": a.name, "kind": "delegation", "structural": True})
        if AGENTS[a.name].allowed_tools:
            # Every tool request passes the policy gate; there is no direct agent -> gateway path.
            edges.append({"source": a.name, "target": "security_policy", "kind": "action_request", "structural": True})

    since = utcnow() - timedelta(hours=max(1, min(hours, 24 * 30)))
    recent = db.scalars(
        select(Task).where(
            Task.workspace_id == p.workspace_id, Task.kind.in_(("execute", "verify")),
            (Task.updated_at >= since) | Task.status.in_(tuple(engine.ACTIVE) + ("awaiting_approval",)),
        ).order_by(Task.created_at.desc()).limit(200)
    )
    for t in recent:
        agent = by_id.get(t.assigned_agent_id)
        if agent is None:
            continue
        src, dst = ("orchestrator", agent.name) if t.kind == "execute" else (agent.name, "orchestrator")
        edges.append({
            "source": src, "target": dst, "kind": "delegation" if t.kind == "execute" else "verification",
            "structural": False, "task_id": str(t.id), "goal_id": str(t.goal_id) if t.goal_id else None,
            "title": t.title, "status": t.status, "updated_at": t.updated_at.isoformat(),
        })
    calls = db.scalars(
        select(ToolExecution).where(ToolExecution.workspace_id == p.workspace_id, ToolExecution.started_at >= since)
        .order_by(ToolExecution.started_at.desc()).limit(200)
    )
    for c in calls:
        common = {"structural": False, "task_id": str(c.task_id) if c.task_id else None, "tool": c.tool_name,
                  "tool_execution_id": str(c.id), "status": c.status, "updated_at": c.started_at.isoformat(),
                  "decision": (c.policy_decision or {}).get("decision")}
        edges.append({"source": c.agent_name, "target": "security_policy", "kind": "action_request",
                      "title": f"{c.tool_name} request", **common})
        if c.status in ("succeeded", "failed", "running", "dispatched"):
            edges.append({"source": "security_policy", "target": "tool_gateway", "kind": "authorized_execution",
                          "title": f"{c.tool_name} executed", **common})
    for j in db.scalars(select(JobLease).where(JobLease.workspace_id == p.workspace_id, JobLease.created_at >= since)
                        .order_by(JobLease.created_at.desc()).limit(100)):
        edges.append({"source": "tool_gateway", "target": f"node:{j.node_id}", "kind": "leased_job", "structural": False,
                      "task_id": str(j.task_id) if j.task_id else None, "job_id": str(j.id),
                      "tool_execution_id": str(j.tool_execution_id) if j.tool_execution_id else None,
                      "title": f"{j.payload.get('tool', j.capability)} job", "status": j.status,
                      "updated_at": (j.finished_at or j.leased_at or j.created_at).isoformat()})
    return {"nodes": nodes, "edges": edges, "generated_at": utcnow().isoformat(),
            "kill_switch": ws.paused_at is not None}


def _by_name(db, p: Principal, name: str) -> Agent:
    rows = sync_agents(db, p.workspace_id)
    if name not in rows:
        raise NotFound("Agent not found")
    return rows[name]


@router.get("/{name}", response_model=AgentOut)
def get_agent(name: str, db: DB, p: Read) -> AgentOut:
    return _out(db, _by_name(db, p, name))


@router.get("/{name}/executions", response_model=list[AgentExecutionOut])
def agent_executions(name: str, db: DB, p: Read, limit: int = 50) -> list[AgentExecutionOut]:
    a = _by_name(db, p, name)
    rows = db.scalars(
        select(AgentExecution).where(AgentExecution.agent_id == a.id)
        .order_by(AgentExecution.started_at.desc()).limit(max(1, min(limit, 200)))
    )
    return [AgentExecutionOut.model_validate(r) for r in rows]


@router.patch("/{name}", response_model=AgentOut, summary="Enable/disable an agent or change its model settings")
def update_agent(name: str, body: AgentUpdate, request: Request, db: DB, p: Manage) -> AgentOut:
    a = _by_name(db, p, name)
    changes = body.model_dump(exclude_unset=True)
    if "enabled" in changes:
        a.enabled = bool(changes.pop("enabled"))
    model_keys = {"model", "provider", "effort", "max_tokens"}
    if model_keys & changes.keys():
        a.model_config_ = {**a.model_config_, **{k: changes[k] for k in model_keys if k in changes}}
    limit_keys = {"timeout_seconds", "max_attempts"}
    if limit_keys & changes.keys():
        a.limits = {**a.limits, **{k: changes[k] for k in limit_keys if k in changes}}
    a.config_version += 1
    audit.record(db, action="agent.update", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="agent", resource_id=a.id,
                 details=body.model_dump(exclude_unset=True), ip=client_ip(request))
    db.flush()
    return _out(db, a)
