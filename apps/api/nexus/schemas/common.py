from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    actor_type: str
    actor_id: str | None
    action: str
    resource_type: str | None
    resource_id: str | None
    outcome: str
    payload_hash: str | None
    details: dict[str, Any]
    ip: str | None
    request_id: str | None
    created_at: datetime


class ComponentHealth(BaseModel):
    status: str  # ok | degraded | down | not_configured
    detail: str | None = None
    latency_ms: float | None = None


class HealthOut(BaseModel):
    status: str
    version: str
    environment: str
    components: dict[str, ComponentHealth]
