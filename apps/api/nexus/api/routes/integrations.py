"""Integrations: the connector catalog, per-workspace setup, connection tests and permissions.

Credentials are write-only: the API accepts them, encrypts them at rest and only ever reports which
fields are set. Only owners (`integrations:manage`) can change anything, and saving or re-enabling
needs their password.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from nexus.api.deps import DB, client_ip, require
from nexus.core.ratelimit import get_rate_limiter
from nexus.integrations import service as svc
from nexus.integrations.catalog import CONNECTORS
from nexus.services.auth import Principal

router = APIRouter(prefix="/integrations", tags=["integrations"])

Reader = Annotated[Principal, Depends(require("integrations:read"))]
Manager = Annotated[Principal, Depends(require("integrations:manage"))]


class SaveBody(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)
    # Only the fields sent are replaced; omitted or empty fields keep their saved value.
    secrets: dict[str, str] = Field(default_factory=dict, max_length=10)
    clear_secrets: list[str] = Field(default_factory=list, max_length=10)
    scopes: list[str] = Field(default_factory=list, max_length=20)
    enabled: bool | None = None
    password: str | None = Field(default=None, max_length=200)


class EnableBody(BaseModel):
    password: str | None = Field(default=None, max_length=200)


@router.get("/catalog", summary="Every connector, what it needs and which tools each permission unlocks")
def catalog(_: Reader) -> list[dict[str, Any]]:
    return svc.catalog()


@router.get("", summary="Integrations in this workspace (credentials are never returned)")
def list_integrations(db: DB, p: Reader) -> list[dict[str, Any]]:
    return [svc.view(db, p.workspace_id, c, svc.get_row(db, p.workspace_id, c.key))
            for c in CONNECTORS.values() if c.available]


@router.get("/{key}")
def get_integration(key: str, db: DB, p: Reader) -> dict[str, Any]:
    conn = svc.connector_or_404(key)
    return svc.view(db, p.workspace_id, conn, svc.get_row(db, p.workspace_id, key))


@router.put("/{key}", summary="Set up or change an integration (needs your password)")
def save(key: str, body: SaveBody, request: Request, db: DB, p: Manager) -> dict[str, Any]:
    row = svc.save(db, workspace_id=p.workspace_id, user_id=p.user_id, key=key, config=body.config,
                   secrets=body.secrets, clear_secrets=body.clear_secrets, scopes=body.scopes, enabled=body.enabled,
                   password=body.password, ip=client_ip(request))
    return svc.view(db, p.workspace_id, svc.connector_or_404(key), row)


@router.post("/{key}/test", summary="Test the connection (see each connector's test note for what it does)")
def test(key: str, request: Request, db: DB, p: Manager) -> dict[str, Any]:
    get_rate_limiter().hit(f"integration-test:{p.workspace_id}:{key}", limit=10, window_seconds=60)
    result = svc.run_test(db, workspace_id=p.workspace_id, user_id=p.user_id, key=key, ip=client_ip(request))
    view = svc.view(db, p.workspace_id, svc.connector_or_404(key), svc.get_row(db, p.workspace_id, key))
    return {"ok": result.ok, "detail": result.detail, "integration": view}


@router.post("/{key}/disable", summary="Turn off: agents can't use it; pending approvals for it are voided")
def disable(key: str, request: Request, db: DB, p: Manager) -> dict[str, Any]:
    row = svc.set_enabled(db, workspace_id=p.workspace_id, user_id=p.user_id, key=key, enabled=False,
                          password=None, ip=client_ip(request))
    return svc.view(db, p.workspace_id, svc.connector_or_404(key), row)


@router.post("/{key}/enable", summary="Turn back on (needs your password)")
def enable(key: str, body: EnableBody, request: Request, db: DB, p: Manager) -> dict[str, Any]:
    row = svc.set_enabled(db, workspace_id=p.workspace_id, user_id=p.user_id, key=key, enabled=True,
                          password=body.password, ip=client_ip(request))
    return svc.view(db, p.workspace_id, svc.connector_or_404(key), row)


@router.delete("/{key}", status_code=204, summary="Disconnect: deletes the saved credentials and settings")
def disconnect(key: str, request: Request, db: DB, p: Manager) -> None:
    svc.disconnect(db, workspace_id=p.workspace_id, user_id=p.user_id, key=key, ip=client_ip(request))
