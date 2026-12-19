"""Agents, agent executions, tool registry, tool executions and approvals."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from nexus.db.base import Base, JSONType, Timestamps, UTCDateTime, UUIDPk, utcnow


class Agent(UUIDPk, Timestamps, Base):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_agents_workspace_name"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))  # stable key, e.g. "research"
    display_name: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(30))  # orchestrator | agent | auditor | policy_gate
    description: Mapped[str] = mapped_column(Text, default="")
    placement: Mapped[str] = mapped_column(String(20), default="cloud")  # cloud | sandbox | local
    capabilities: Mapped[list] = mapped_column(JSONType, default=list)
    allowed_tools: Mapped[list] = mapped_column(JSONType, default=list)
    model_config_: Mapped[dict] = mapped_column("model_config", JSONType, default=dict)
    limits: Mapped[dict] = mapped_column(JSONType, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="idle")  # idle | busy | error | disabled
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    config_version: Mapped[int] = mapped_column(Integer, default=1)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class AgentExecution(UUIDPk, Base):
    __tablename__ = "agent_executions"
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="running")
    input: Mapped[dict] = mapped_column(JSONType, default=dict)
    output: Mapped[dict | None] = mapped_column(JSONType)
    error: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class Tool(UUIDPk, Timestamps, Base):
    """Persisted view of the code-defined tool registry (definitions live in code, not the DB)."""

    __tablename__ = "tools"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_tools_name_version"),)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[str] = mapped_column(String(20), default="1")
    description: Mapped[str] = mapped_column(Text, default="")
    risk_tier: Mapped[str] = mapped_column(String(4))  # T0 | T1 | T2 | T3
    input_schema: Mapped[dict] = mapped_column(JSONType, default=dict)
    output_schema: Mapped[dict] = mapped_column(JSONType, default=dict)
    required_permissions: Mapped[list] = mapped_column(JSONType, default=list)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=30)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class ToolExecution(UUIDPk, Base):
    __tablename__ = "tool_executions"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    agent_name: Mapped[str | None] = mapped_column(String(60))
    tool_name: Mapped[str] = mapped_column(String(100))
    tool_version: Mapped[str] = mapped_column(String(20), default="1")
    args: Mapped[dict] = mapped_column(JSONType, default=dict)
    args_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20))  # denied | awaiting_approval | running | succeeded | failed
    policy_decision: Mapped[dict] = mapped_column(JSONType, default=dict)
    result: Mapped[dict | None] = mapped_column(JSONType)
    error: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class Approval(UUIDPk, Timestamps, Base):
    __tablename__ = "approvals"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    tool_execution_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tool_executions.id", ondelete="CASCADE"), index=True)
    step_up_required: Mapped[bool] = mapped_column(Boolean, default=False)
    tool_name: Mapped[str] = mapped_column(String(100))
    tool_version: Mapped[str] = mapped_column(String(20), default="1")
    action_summary: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, default="")
    consequences: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    payload_hash: Mapped[str] = mapped_column(String(64))
    risk_tier: Mapped[str] = mapped_column(String(4))
    requested_by_agent: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending|approved|rejected|expired|consumed
    approver_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decision_note: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    policy_version: Mapped[str] = mapped_column(String(20), default="1")
