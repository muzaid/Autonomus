"""Authentication: bootstrap, login, refresh-token rotation, logout and principal resolution."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import jwt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nexus.core.config import get_settings
from nexus.core.errors import Conflict, Forbidden, Unauthorized
from nexus.core.security import (
    constant_time_equals,
    create_access_token,
    decode_access_token,
    dummy_verify,
    hash_password,
    hash_token,
    new_opaque_token,
    utcnow,
    verify_password,
)
from nexus.models import AuthSession, User, Workspace
from nexus.services import audit
from nexus.services.rbac import get_system_role, role_permission_codes


@dataclass(frozen=True)
class Principal:
    """An authenticated human user. Agents never receive a Principal."""

    user_id: uuid.UUID
    workspace_id: uuid.UUID
    session_id: uuid.UUID
    role: str
    permissions: frozenset[str] = field(default_factory=frozenset)

    def has(self, perm: str) -> bool:
        return perm in self.permissions


@dataclass
class IssuedTokens:
    access_token: str
    refresh_token: str
    user: User
    session: AuthSession


def _issue(db: Session, user: User, *, ip: str | None, user_agent: str | None) -> IssuedTokens:
    s = get_settings()
    now = utcnow()
    refresh = new_opaque_token()
    sess = AuthSession(
        user_id=user.id,
        refresh_token_hash=hash_token(refresh),
        created_at=now,
        last_used_at=now,
        expires_at=now + timedelta(days=s.refresh_token_ttl_days),
        ip=ip,
        user_agent=(user_agent or "")[:400] or None,
    )
    db.add(sess)
    db.flush()
    access = create_access_token(
        user_id=user.id, workspace_id=user.workspace_id, session_id=sess.id, role=user.role.name
    )
    return IssuedTokens(access, refresh, user, sess)


def bootstrap(
    db: Session,
    *,
    workspace_name: str,
    email: str,
    display_name: str,
    password: str,
    token: str | None,
    ip: str | None,
    user_agent: str | None,
) -> IssuedTokens:
    s = get_settings()
    if s.bootstrap_token:
        if not token or not constant_time_equals(token, s.bootstrap_token):
            raise Forbidden("Invalid bootstrap token")
    if db.scalar(select(func.count()).select_from(User)) > 0:
        raise Conflict("NEXUS is already initialised; sign in instead", code="already_bootstrapped")
    ws = Workspace(name=workspace_name, settings={})
    db.add(ws)
    db.flush()
    owner = get_system_role(db, "owner")
    user = User(
        workspace_id=ws.id,
        email=email.lower(),
        display_name=display_name,
        password_hash=hash_password(password),
        role_id=owner.id,
        status="active",
        last_login_at=utcnow(),
    )
    db.add(user)
    db.flush()
    db.refresh(user)
    from nexus.agents.registry import sync_agents

    sync_agents(db, ws.id)
    audit.record(
        db, action="workspace.bootstrap", outcome="success", actor_type="user", actor_id=user.id,
        workspace_id=ws.id, resource_type="workspace", resource_id=ws.id, ip=ip,
    )
    return _issue(db, user, ip=ip, user_agent=user_agent)


def login(db: Session, *, email: str, password: str, ip: str | None, user_agent: str | None) -> IssuedTokens:
    user = db.scalar(select(User).where(User.email == email.lower()))
    if user is None or not user.password_hash:
        dummy_verify(password)
        audit.record_independent(
            action="auth.login", outcome="failure", actor_type="anonymous", ip=ip, details={"reason": "unknown_user"}
        )
        raise Unauthorized("Invalid email or password")
    if not verify_password(password, user.password_hash):
        audit.record_independent(
            action="auth.login", outcome="failure", actor_type="user", actor_id=user.id,
            workspace_id=user.workspace_id, ip=ip, details={"reason": "bad_password"},
        )
        raise Unauthorized("Invalid email or password")
    if user.status != "active":
        audit.record_independent(
            action="auth.login", outcome="denied", actor_type="user", actor_id=user.id,
            workspace_id=user.workspace_id, ip=ip, details={"reason": "disabled"},
        )
        raise Unauthorized("Invalid email or password")
    user.last_login_at = utcnow()
    issued = _issue(db, user, ip=ip, user_agent=user_agent)
    audit.record(
        db, action="auth.login", outcome="success", actor_type="user", actor_id=user.id,
        workspace_id=user.workspace_id, resource_type="session", resource_id=issued.session.id, ip=ip,
    )
    return issued


def refresh(db: Session, *, refresh_token: str, ip: str | None, user_agent: str | None) -> IssuedTokens:
    sess = db.scalar(select(AuthSession).where(AuthSession.refresh_token_hash == hash_token(refresh_token)))
    now = utcnow()
    if sess is None or sess.revoked_at is not None or _aware(sess.expires_at) <= now:
        raise Unauthorized("Session expired; sign in again")
    user = db.get(User, sess.user_id)
    if user is None or user.status != "active":
        raise Unauthorized("Session expired; sign in again")
    # Rotate: the presented refresh token is single-use.
    new_refresh = new_opaque_token()
    sess.refresh_token_hash = hash_token(new_refresh)
    sess.last_used_at = now
    sess.ip = ip
    access = create_access_token(
        user_id=user.id, workspace_id=user.workspace_id, session_id=sess.id, role=user.role.name
    )
    return IssuedTokens(access, new_refresh, user, sess)


def revoke_session(db: Session, session_id: uuid.UUID) -> None:
    sess = db.get(AuthSession, session_id)
    if sess and sess.revoked_at is None:
        sess.revoked_at = utcnow()


def revoke_all_sessions(db: Session, user_id: uuid.UUID, *, except_session: uuid.UUID | None = None) -> int:
    n = 0
    for sess in db.scalars(select(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))):
        if sess.id != except_session:
            sess.revoked_at = utcnow()
            n += 1
    return n


def _aware(dt):
    # SQLite returns naive datetimes; values are always stored in UTC.
    from datetime import UTC

    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def resolve_principal(db: Session, token: str) -> Principal:
    try:
        claims = decode_access_token(token)
        user_id = uuid.UUID(claims["sub"])
        session_id = uuid.UUID(claims["sid"])
        workspace_id = uuid.UUID(claims["wid"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise Unauthorized("Invalid or expired access token") from None
    sess = db.get(AuthSession, session_id)
    if sess is None or sess.revoked_at is not None or sess.user_id != user_id or _aware(sess.expires_at) <= utcnow():
        raise Unauthorized("Session revoked or expired")
    user = db.get(User, user_id)
    if user is None or user.status != "active" or user.workspace_id != workspace_id:
        raise Unauthorized("Account unavailable")
    # Role and permissions are read from the DB on every request, so role changes apply immediately.
    return Principal(
        user_id=user.id,
        workspace_id=user.workspace_id,
        session_id=sess.id,
        role=user.role.name,
        permissions=frozenset(role_permission_codes(user.role)),
    )
