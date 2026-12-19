"""Deterministic policy engine. No model output can change these rules.

Decision order (first match wins):
  1. kill switch active                         -> deny
  2. tool not registered                        -> deny
  3. agent not allowlisted for the tool (code)  -> deny
  4. agent disabled                             -> deny
  5. arguments fail the tool's input schema     -> deny
  6. goal owner inactive or lacks permissions   -> deny
  7. tool's integration not set up, off, untested/failing, scope not granted, or arguments outside
     its settings (e.g. repository allowlist)   -> deny (never ask a human to approve something that cannot run)
  8. local-node tool with no active node granted that capability / folder -> deny
  9. per-task tool budget exhausted             -> deny
 10. tier T0/T1 -> allow; T2 -> approval; T3 -> approval + step-up re-authentication
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nexus.agents.registry import AGENTS
from nexus.core.config import get_settings
from nexus.models import Agent, ToolExecution, User, Workspace
from nexus.services.rbac import role_permission_codes
from nexus.tools.registry import get_tool

Decision = Literal["allow", "approval_required", "deny"]


@dataclass
class PolicyDecision:
    decision: Decision
    reasons: list[str] = field(default_factory=list)
    risk_tier: str | None = None
    step_up: bool = False
    normalized_args: dict[str, Any] | None = None
    policy_version: str = field(default_factory=lambda: get_settings().policy_version)

    def as_dict(self) -> dict[str, Any]:
        return {"decision": self.decision, "reasons": self.reasons, "risk_tier": self.risk_tier,
                "step_up": self.step_up, "policy_version": self.policy_version}


def _deny(reason: str, tier: str | None = None) -> PolicyDecision:
    return PolicyDecision("deny", [reason], tier)


def evaluate(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    agent_name: str,
    tool_name: str,
    args: Any,
    owner_user_id: uuid.UUID,
) -> PolicyDecision:
    ws = db.get(Workspace, workspace_id)
    if ws is None or ws.paused_at is not None:
        return _deny("Kill switch is active: all agent tool use is paused")
    spec = get_tool(tool_name)
    if spec is None:
        return _deny(f"Tool {tool_name!r} is not registered")
    agent_spec = AGENTS.get(agent_name)
    if agent_spec is None or tool_name not in agent_spec.allowed_tools:
        return _deny(f"Agent {agent_name!r} is not allowed to use {tool_name}", spec.risk_tier)
    agent_row = db.scalar(select(Agent).where(Agent.workspace_id == workspace_id, Agent.name == agent_name))
    if agent_row is None or not agent_row.enabled:
        return _deny(f"Agent {agent_name!r} is disabled", spec.risk_tier)
    if not isinstance(args, dict):
        return _deny("Tool arguments must be a JSON object", spec.risk_tier)
    try:
        normalized = spec.input_model.model_validate(args).model_dump(mode="json")
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        return _deny(f"Invalid arguments for {tool_name}: {', '.join(fields)}", spec.risk_tier)
    owner = db.get(User, owner_user_id)
    if owner is None or owner.status != "active" or owner.workspace_id != workspace_id:
        return _deny("The goal owner's account is not active", spec.risk_tier)
    missing = [p for p in spec.required_permissions if p not in role_permission_codes(owner.role)]
    if missing:
        return _deny(f"The goal owner lacks permission: {', '.join(missing)}", spec.risk_tier)
    if spec.integration:
        from nexus.integrations.service import tool_problem

        problem = tool_problem(db, workspace_id, spec, normalized)
        if problem:
            return _deny(problem, spec.risk_tier)
    elif not spec.configured():
        return _deny(f"{tool_name} is not configured on this server", spec.risk_tier)
    if spec.node_capability:
        from nexus.nodes.service import eligibility_problem

        problem = eligibility_problem(db, workspace_id, spec, normalized)
        if problem:
            return _deny(problem, spec.risk_tier)
    used = db.scalar(select(func.count()).select_from(ToolExecution).where(ToolExecution.task_id == task_id))
    if used >= get_settings().max_tool_calls_per_task:
        return _deny("Tool-call budget for this task is exhausted", spec.risk_tier)
    if spec.risk_tier in ("T0", "T1"):
        return PolicyDecision("allow", [f"{spec.risk_tier} tool within scope"], spec.risk_tier, normalized_args=normalized)
    return PolicyDecision(
        "approval_required",
        [f"{spec.risk_tier} tools always need explicit human approval"],
        spec.risk_tier,
        step_up=spec.requires_step_up,
        normalized_args=normalized,
    )
