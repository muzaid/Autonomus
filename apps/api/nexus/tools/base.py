"""Tool contract. Every tool an agent can request is declared here and nowhere else.

A tool defines its name, description, typed input/output schemas, required permissions, risk tier,
timeout, approval requirement and logging behaviour. Adapters receive an already-authorised call;
authorisation itself lives in `nexus.tools.policy` and is re-checked inside `run_tool`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session

RiskTier = Literal["T0", "T1", "T2", "T3"]

TIER_DESCRIPTIONS = {
    "T0": "Read-only: may run automatically within scope",
    "T1": "Reversible internal change: may run automatically if allowlisted",
    "T2": "Externally visible: human approval required",
    "T3": "High impact or destructive: approval plus re-authentication required",
}


class ToolError(RuntimeError):
    """A tool failed in a way the agent should be told about (not a policy decision)."""

    retryable = False


class ToolNotConfigured(ToolError):
    pass


@dataclass
class ToolContext:
    db: Session
    workspace_id: uuid.UUID
    task_id: uuid.UUID
    agent_name: str
    owner_user_id: uuid.UUID
    idempotency_key: str
    # Integration tools: decrypted settings + credentials for this one call (nexus.integrations.base.Resolved).
    integration: Any = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    risk_tier: RiskTier
    required_permissions: tuple[str, ...]
    handler: Callable[[ToolContext, Any], BaseModel]
    version: str = "1"
    timeout_seconds: int = 30
    # Human-readable sentence describing what approving this call will do (uses input fields).
    consequence: str = ""
    # Fields whose values are not written to audit logs (only hashed).
    sensitive_fields: tuple[str, ...] = field(default_factory=tuple)
    configured: Callable[[], bool] = lambda: True
    # Tools that use the request's DB session run on the worker thread (no thread hop).
    uses_db: bool = False
    # Local-node tools: the capability a node must be granted, and the folder access the call needs.
    node_capability: str | None = None
    node_root_access: Literal["read", "write"] | None = None
    # Integration tools: the connector that must be set up, and the scope it must have granted.
    integration: str | None = None
    integration_scope: str | None = None

    @property
    def requires_approval(self) -> bool:
        return self.risk_tier in ("T2", "T3")

    @property
    def requires_step_up(self) -> bool:
        return self.risk_tier == "T3"

    def summary(self, args: dict[str, Any]) -> str:
        try:
            return self.consequence.format(**args) if self.consequence else f"Run {self.name}"
        except (KeyError, IndexError, ValueError):
            return f"Run {self.name}"

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "risk_tier": self.risk_tier,
            "risk_description": TIER_DESCRIPTIONS[self.risk_tier],
            "required_permissions": list(self.required_permissions),
            "requires_approval": self.requires_approval,
            "requires_step_up": self.requires_step_up,
            "timeout_seconds": self.timeout_seconds,
            "input_schema": self.input_model.model_json_schema(),
            "output_schema": self.output_model.model_json_schema(),
            "configured": self.configured(),
            "runs_on": "local_node" if self.node_capability else "server",
            "node_capability": self.node_capability,
            "integration": self.integration,
            "integration_scope": self.integration_scope,
        }
