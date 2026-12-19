from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GoalCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    objective: str = Field(min_length=1, max_length=20000)
    success_criteria: list[str] = Field(default_factory=list, max_length=20)
    constraints: list[str] = Field(default_factory=list, max_length=20)
    require_plan_review: bool = True
    conversation_id: uuid.UUID | None = None


class ClarificationAnswer(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=5000)


class ClarifyRequest(BaseModel):
    answers: list[ClarificationAnswer] = Field(min_length=1, max_length=10)


class TaskEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    task_id: uuid.UUID
    event_type: str
    from_status: str | None
    to_status: str | None
    actor_type: str
    actor_id: str | None
    payload: dict[str, Any]
    created_at: datetime


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    goal_id: uuid.UUID | None
    parent_task_id: uuid.UUID | None
    title: str
    kind: str
    agent_name: str | None
    step_key: str | None
    status: str
    priority: int
    attempts: int
    max_attempts: int
    error: str | None
    input: dict[str, Any]
    output: dict[str, Any] | None
    next_run_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    depends_on: list[uuid.UUID] = Field(default_factory=list)


class AgentExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    task_id: uuid.UUID | None
    status: str
    model: str | None
    input_tokens: int
    output_tokens: int
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class ToolExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    tool_name: str
    agent_name: str | None
    args: dict[str, Any]
    status: str
    policy_decision: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class TaskDetail(TaskOut):
    events: list[TaskEventOut]
    executions: list[AgentExecutionOut]
    tool_calls: list[ToolExecutionOut] = Field(default_factory=list)


class GoalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    objective: str
    success_criteria: list[str]
    constraints: list[str]
    status: str
    status_reason: str | None
    require_plan_review: bool
    plan: dict[str, Any] | None
    clarifications: list[dict[str, Any]]
    final_report: dict[str, Any] | None
    conversation_id: uuid.UUID | None
    automation_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime
    progress: dict[str, Any] = Field(default_factory=dict)


class GoalDetail(GoalOut):
    tasks: list[TaskOut]


class AgentOut(BaseModel):
    id: uuid.UUID
    name: str
    display_name: str
    type: str
    description: str
    responsibilities: str
    placement: str
    capabilities: list[str]
    allowed_tools: list[str]
    assignable: bool
    status: str
    enabled: bool
    model_settings: dict[str, Any]
    limits: dict[str, Any]
    output_schema: dict[str, Any]
    last_heartbeat_at: datetime | None
    current_tasks: list[dict[str, Any]]
    stats: dict[str, Any]


class AgentUpdate(BaseModel):
    enabled: bool | None = None
    model: str | None = Field(default=None, max_length=100)
    provider: str | None = Field(default=None, pattern="^(anthropic|openai_compatible|local)$")
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max)$")
    max_tokens: int | None = Field(default=None, ge=256, le=64000)
    timeout_seconds: int | None = Field(default=None, ge=10, le=600)
    max_attempts: int | None = Field(default=None, ge=1, le=10)


class ConversationCreate(BaseModel):
    title: str = Field(default="New conversation", min_length=1, max_length=300)


class ConversationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=300)


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    channel: str
    created_at: datetime
    updated_at: datetime


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=20000)


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    conversation_id: uuid.UUID
    role: str
    content: str
    agent_name: str | None
    meta: dict[str, Any]
    created_at: datetime
