"""Integration lifecycle: save (encrypted credentials), test, enable/disable, disconnect, and the
policy question "may this tool call use this integration right now?".

Lifecycle: not set up -> configured (saved, untested) -> connected (test passed) | error.
Any change to settings or credentials returns it to `configured` until it is tested again.
Saving, widening scopes and re-enabling need the administrator's password.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.core import secretbox
from nexus.core.errors import AppError, NotFound, Unauthorized
from nexus.core.security import verify_password
from nexus.db.base import utcnow
from nexus.integrations.base import Connector, Resolved, TestResult
from nexus.integrations.catalog import CONNECTORS, get_connector
from nexus.models import Approval, Integration, IntegrationSecret, User
from nexus.services import audit

MAX_SECRET_CHARS = 4000


class IntegrationInvalid(AppError):
    status_code, code = 422, "integration_invalid"


def connector_or_404(key: str) -> Connector:
    conn = get_connector(key)
    if conn is None:
        raise NotFound(f"Unknown integration {key!r}")
    return conn


def get_row(db: Session, workspace_id: uuid.UUID, key: str) -> Integration | None:
    return db.scalar(select(Integration).where(Integration.workspace_id == workspace_id, Integration.provider == key))


def tools_for(key: str) -> list:
    from nexus.tools.registry import TOOLS

    return [t for t in TOOLS.values() if t.integration == key]


def _secrets(db: Session, row: Integration) -> dict[str, Any]:
    sec = db.get(IntegrationSecret, row.id)
    return secretbox.decrypt(sec.ciphertext) if sec else {}


def resolve(db: Session, workspace_id: uuid.UUID, key: str) -> Resolved | None:
    """Settings + decrypted credentials for one call (workspace setup first, then server environment)."""
    conn = get_connector(key)
    if conn is None:
        return None
    row = get_row(db, workspace_id, key)
    if row is None:
        return conn.from_environment() if conn.from_environment else None
    return Resolved(connector=key, config=dict(row.config or {}), secrets=_secrets(db, row),
                    scopes=list(row.scopes or []), integration_id=str(row.id))


def tool_problem(db: Session, workspace_id: uuid.UUID, spec, args: dict[str, Any] | None) -> str | None:
    """Why `spec` can't use its integration now (policy rule 7), or None if it can."""
    conn = get_connector(spec.integration or "")
    if conn is None or not conn.available:
        return f"{spec.name} is not available on this server"
    row = get_row(db, workspace_id, conn.key)
    scope = conn.scope(spec.integration_scope or "")
    if row is None:
        env = conn.from_environment() if conn.from_environment else None
        if env is None:
            return f"{conn.name} is not set up in this workspace (an owner can connect it under Integrations)"
        config = env.config
    else:
        if not row.enabled:
            return f"{conn.name} is turned off in this workspace"
        if row.status == "error":
            return f"{conn.name} connection is failing: {row.last_error or 'see Integrations'}"
        if row.status != "connected":
            return f"{conn.name} hasn't passed a connection test yet"
        if spec.integration_scope not in (row.scopes or []):
            label = scope.label if scope else spec.integration_scope
            return f"{conn.name} hasn't been granted the '{label}' permission"
        config = row.config or {}
    if args is not None and conn.check_args:
        return conn.check_args(config, spec.name, args)
    return None


# ---------------------------------------------------------------- views

def view(db: Session, workspace_id: uuid.UUID, conn: Connector, row: Integration | None) -> dict[str, Any]:
    from nexus.agents.registry import AGENTS

    env = conn.from_environment() if (row is None and conn.from_environment) else None
    sec = db.get(IntegrationSecret, row.id) if row else None
    granted = list(row.scopes or []) if row else (env.scopes if env else [])
    tools = [{
        "name": t.name, "risk_tier": t.risk_tier, "scope": t.integration_scope,
        "granted": t.integration_scope in granted,
        "agents": [a.name for a in AGENTS.values() if t.name in a.allowed_tools],
    } for t in tools_for(conn.key)]
    if row is None:
        return {"connector": conn.key, "source": "environment" if env else None,
                "status": "connected" if env else "not_configured", "enabled": bool(env),
                "display_name": conn.name, "config": _public_env_config(env), "scopes": granted,
                "secrets_set": [k for k, v in (env.secrets if env else {}).items() if v],
                "health_detail": "Set by the server environment (NEXUS_SMTP_*); set it up here to manage it in the app"
                if env else None, "last_checked_at": None, "last_error": None, "updated_at": None, "tools": tools}
    return {
        "connector": conn.key, "source": "workspace", "status": row.status, "enabled": row.enabled,
        "display_name": row.display_name, "config": dict(row.config or {}), "scopes": granted,
        "secrets_set": list(sec.fields) if sec else [], "health_detail": row.health_detail,
        "last_checked_at": row.last_health_check, "last_error": row.last_error, "updated_at": row.updated_at,
        "tools": tools,
    }


def _public_env_config(env: Resolved | None) -> dict[str, Any]:
    return dict(env.config) if env else {}


# ---------------------------------------------------------------- changes

def _check_password(db: Session, user_id: uuid.UUID, password: str | None, *, workspace_id, key: str, ip) -> None:
    user = db.get(User, user_id)
    if not password or not user or not user.password_hash or not verify_password(password, user.password_hash):
        # Recorded in its own transaction: the request's transaction is rolled back by the error below.
        # Called before this request writes anything, so it never waits on the request's own locks.
        audit.record_independent(action="integration.step_up", outcome="failure", actor_type="user",
                                 actor_id=user_id, workspace_id=workspace_id, resource_type="integration",
                                 resource_id=key, ip=ip)
        raise Unauthorized("Re-enter your password to change this integration's credentials or permissions", code="reauth_failed")


def _validated_config(conn: Connector, config: dict[str, Any]) -> dict[str, Any]:
    if conn.config_model is None:
        return {}
    try:
        return conn.config_model.model_validate(config).model_dump(mode="json")
    except ValidationError as exc:
        problems = [f"{'.'.join(str(p) for p in e['loc']) or 'settings'}: {e['msg']}" for e in exc.errors()]
        raise IntegrationInvalid("; ".join(problems)) from exc


def save(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, key: str, config: dict[str, Any],
         secrets: dict[str, str], clear_secrets: list[str], scopes: list[str], enabled: bool | None,
         password: str | None, ip: str | None) -> Integration:
    conn = connector_or_404(key)
    if not conn.available:
        raise IntegrationInvalid(f"{conn.name} can't be set up in this build: {conn.unavailable_reason}")
    known_secrets = {f.key for f in conn.secret_fields}
    unknown = sorted((set(secrets) | set(clear_secrets)) - known_secrets)
    if unknown:
        raise IntegrationInvalid(f"Unknown credential fields: {', '.join(unknown)}")
    bad_scopes = sorted(set(scopes) - {s.key for s in conn.scopes})
    if bad_scopes:
        raise IntegrationInvalid(f"Unknown permissions: {', '.join(bad_scopes)}")
    if any(len(v) > MAX_SECRET_CHARS for v in secrets.values()):
        raise IntegrationInvalid("A credential value is too long")
    _check_password(db, user_id, password, workspace_id=workspace_id, key=key, ip=ip)

    new_config = _validated_config(conn, config)
    row = get_row(db, workspace_id, key)
    try:
        current = _secrets(db, row) if row else {}
    except secretbox.SecretsUnavailable:
        current = {}  # the old ciphertext is unreadable; the administrator is replacing it now
    merged = {k: v for k, v in current.items() if k not in clear_secrets}
    merged.update({k: v.strip() for k, v in secrets.items() if v and v.strip()})
    missing = [f.label for f in conn.secret_fields if f.required and not merged.get(f.key)]
    if missing:
        raise IntegrationInvalid(f"Enter: {', '.join(missing)}")
    if conn.validate:
        problem = conn.validate(new_config, merged)
        if problem:
            raise IntegrationInvalid(problem)

    created = row is None
    if created:
        row = Integration(workspace_id=workspace_id, provider=key, display_name=conn.name, created_by=user_id,
                          status="configured", enabled=True, scopes=[], config={})
        db.add(row)
        db.flush()
    changed = created or new_config != (row.config or {}) or merged != current
    removed_scopes = sorted(set(row.scopes or []) - set(scopes))
    added_scopes = sorted(set(scopes) - set(row.scopes or []))
    row.config, row.scopes, row.updated_by = new_config, sorted(set(scopes)), user_id
    if enabled is not None:
        row.enabled = enabled
    if changed:
        row.status, row.health_detail, row.last_error = "configured", None, None
    sec = db.get(IntegrationSecret, row.id)
    if merged:
        if sec is None:
            sec = IntegrationSecret(integration_id=row.id, ciphertext="", key_id="", fields=[])
            db.add(sec)
        sec.ciphertext, sec.key_id, sec.fields = secretbox.encrypt(merged), secretbox.key_id(), sorted(merged)
    elif sec is not None:
        db.delete(sec)
    row.encrypted_token_ref = f"integration_secrets:{row.id}" if merged else None
    db.flush()
    if changed or removed_scopes or row.enabled is False:
        _invalidate_pending(db, workspace_id, key, "The integration's settings or permissions changed after the request",
                            only_scopes=None if (changed or not row.enabled) else removed_scopes)
    audit.record(db, action="integration.saved", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=workspace_id, resource_type="integration", resource_id=key, ip=ip,
                 # Field names only, never values. (Key names avoid words the log redactor masks.)
                 details={"created": created, "settings_changed": changed, "stored_fields": sorted(merged),
                          "changed_fields": sorted(k for k in set(merged) | set(current)
                                                   if merged.get(k) != current.get(k)),
                          "scopes_added": added_scopes, "scopes_removed": removed_scopes, "enabled": row.enabled})
    return row


def run_test(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, key: str, ip: str | None) -> TestResult:
    conn = connector_or_404(key)
    if not conn.available or conn.test is None:
        raise IntegrationInvalid(f"{conn.name} can't be tested in this build")
    row = get_row(db, workspace_id, key)
    try:
        resolved = resolve(db, workspace_id, key)
    except secretbox.SecretsUnavailable as exc:
        result = TestResult(False, str(exc))
        resolved = None
    else:
        if resolved is None:
            raise IntegrationInvalid(f"{conn.name} is not set up yet")
        try:
            result = conn.test(resolved.config, resolved.secrets)
        except Exception as exc:  # a connector bug must not look like success
            result = TestResult(False, f"The test failed unexpectedly ({type(exc).__name__})")
    if row is not None:
        row.last_health_check = utcnow()
        row.status = "connected" if result.ok else "error"
        row.health_detail = result.detail[:500] if result.ok else None
        row.last_error = None if result.ok else result.detail[:2000]
    audit.record(db, action="integration.tested", outcome="success" if result.ok else "failure", actor_type="user",
                 actor_id=user_id, workspace_id=workspace_id, resource_type="integration", resource_id=key, ip=ip,
                 details={"detail": result.detail[:500], "source": "workspace" if row else "environment"})
    return result


def set_enabled(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, key: str, enabled: bool,
                password: str | None, ip: str | None) -> Integration:
    connector_or_404(key)
    row = get_row(db, workspace_id, key)
    if row is None:
        raise NotFound("This integration isn't set up in the workspace")
    if enabled and not row.enabled:
        _check_password(db, user_id, password, workspace_id=workspace_id, key=key, ip=ip)
    row.enabled, row.updated_by = enabled, user_id
    if not enabled:
        _invalidate_pending(db, workspace_id, key, "The integration was turned off")
    audit.record(db, action="integration.enabled" if enabled else "integration.disabled", outcome="success",
                 actor_type="user", actor_id=user_id, workspace_id=workspace_id, resource_type="integration",
                 resource_id=key, ip=ip)
    return row


def disconnect(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, key: str, ip: str | None) -> None:
    connector_or_404(key)
    row = get_row(db, workspace_id, key)
    if row is None:
        raise NotFound("This integration isn't set up in the workspace")
    _invalidate_pending(db, workspace_id, key, "The integration was disconnected")
    sec = db.get(IntegrationSecret, row.id)
    if sec is not None:
        db.delete(sec)
        db.flush()  # the credentials go first, explicitly (not only via ON DELETE CASCADE)
    db.delete(row)
    audit.record(db, action="integration.disconnected", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=workspace_id, resource_type="integration", resource_id=key, ip=ip,
                 details={"credentials_deleted": sec is not None})


def mark_failed(db: Session, workspace_id: uuid.UUID, key: str, message: str) -> None:
    """A tool call found the credentials rejected: stop further use until someone re-tests."""
    row = get_row(db, workspace_id, key)
    if row is not None and row.status != "error":
        row.status, row.last_error, row.last_health_check = "error", message[:2000], utcnow()
        audit.record(db, action="integration.failed", outcome="failure", actor_type="system", actor_id="gateway",
                     workspace_id=workspace_id, resource_type="integration", resource_id=key,
                     details={"error": message[:500]})


def _invalidate_pending(db: Session, workspace_id: uuid.UUID, key: str, why: str, *,
                        only_scopes: list[str] | None = None) -> int:
    """Pending approvals for this integration's tools no longer describe what would happen: void them
    and wake the waiting tasks so their agents are told."""
    from nexus.services import approvals

    tools = [t.name for t in tools_for(key) if only_scopes is None or t.integration_scope in only_scopes]
    if not tools:
        return 0
    q = select(Approval).where(Approval.workspace_id == workspace_id, Approval.status == "pending",
                               Approval.tool_name.in_(tools))
    n = 0
    for ap in db.scalars(q):
        approvals.invalidate(db, ap, why)
        n += 1
    return n


def catalog() -> list[dict[str, Any]]:
    from nexus.tools.registry import TOOLS

    out = []
    for conn in CONNECTORS.values():
        d = conn.describe()
        d["tools"] = [{"name": t.name, "risk_tier": t.risk_tier, "scope": t.integration_scope,
                       "description": t.description} for t in TOOLS.values() if t.integration == conn.key]
        out.append(d)
    return out
