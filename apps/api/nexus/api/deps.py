"""Request dependencies: DB session, authenticated principal, permission checks."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from nexus.core.errors import Forbidden, Unauthorized
from nexus.db.session import get_db
from nexus.services import audit
from nexus.services.auth import Principal, resolve_principal

ACCESS_COOKIE = "nexus_access"
REFRESH_COOKIE = "nexus_refresh"
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "nexus"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

DB = Annotated[Session, Depends(get_db)]


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def check_csrf(request: Request) -> None:
    """Cookie-authenticated unsafe requests must carry a custom header (forces a CORS preflight)."""
    if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER, "").lower() != CSRF_VALUE:
        raise Forbidden("Missing CSRF header", code="csrf_failed")


def get_principal(request: Request, db: DB) -> Principal:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    else:
        token = request.cookies.get(ACCESS_COOKIE, "")
        if token:
            check_csrf(request)
    if not token:
        raise Unauthorized("Authentication required")
    principal = resolve_principal(db, token)
    request.state.principal = principal
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require(*perms: str) -> Callable[..., Principal]:
    """Dependency factory: the principal must hold every listed permission."""

    def _dep(request: Request, principal: CurrentPrincipal) -> Principal:
        missing = [p for p in perms if not principal.has(p)]
        if missing:
            audit.record_independent(
                action="authz.denied", outcome="denied", actor_type="user", actor_id=principal.user_id,
                workspace_id=principal.workspace_id, ip=client_ip(request),
                details={"missing": missing, "path": request.url.path, "method": request.method},
            )
            raise Forbidden("You do not have permission to perform this action", details={"missing": missing})
        return principal

    return _dep
