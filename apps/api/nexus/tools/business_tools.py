"""business_snapshot (T0): the Business Hub as agents may see it. Read-only, no contact details."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from nexus.tools.base import ToolContext


class SnapshotInput(BaseModel):
    include_deals: bool = Field(default=True, description="Include up to 50 open deals (no contact details)")


class SnapshotOutput(BaseModel):
    profile: dict[str, Any] | None
    kpis: list[dict[str, Any]]
    pipeline: dict[str, Any]
    open_deals: list[dict[str, Any]]


def handle(ctx: ToolContext, args: SnapshotInput) -> SnapshotOutput:
    from nexus.services.business import snapshot

    data = snapshot(ctx.db, ctx.workspace_id)
    if not args.include_deals:
        data["open_deals"] = []
    return SnapshotOutput.model_validate(data)
