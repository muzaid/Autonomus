from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select

from nexus.api.deps import DB, CurrentPrincipal, client_ip, require
from nexus.api.serializers import me_out, user_out
from nexus.core.errors import AppError, Conflict, NotFound, Unauthorized
from nexus.core.security import hash_password, utcnow, verify_password
from nexus.models import AuthSession, Role, User
from nexus.schemas.common import Page
from nexus.schemas.identity import (
    MeOut,
    PasswordChange,
    ProfileUpdate,
    RoleOut,
    SessionOut,
    UserCreate,
    UserOut,
    UserUpdate,
)
from nexus.services import audit
from nexus.services import auth as auth_service
from nexus.services.auth import Principal
from nexus.services.rbac import get_system_role, role_permission_codes

router = APIRouter(tags=["users"])


def _get_user_in_workspace(db, principal: Principal, user_id: uuid.UUID) -> User:
    user = db.scalar(select(User).where(User.id == user_id, User.workspace_id == principal.workspace_id))
    if user is None:  # 404 (not 403) so other tenants' IDs are not disclosed
        raise NotFound("User not found")
    return user


def _owner_count(db, workspace_id: uuid.UUID) -> int:
    owner = get_system_role(db, "owner")
    return db.scalar(
        select(func.count()).select_from(User).where(
            User.workspace_id == workspace_id, User.role_id == owner.id, User.status == "active"
        )
    )


@router.get("/roles", response_model=list[RoleOut])
def list_roles(db: DB, _: Annotated[Principal, Depends(require("users:read"))]) -> list[RoleOut]:
    roles = db.scalars(select(Role).where(Role.workspace_id.is_(None)).order_by(Role.name))
    return [
        RoleOut(id=r.id, name=r.name, description=r.description, permissions=sorted(role_permission_codes(r)))
        for r in roles
    ]


@router.get("/users", response_model=Page[UserOut])
def list_users(
    db: DB, principal: Annotated[Principal, Depends(require("users:read"))], limit: int = 50, offset: int = 0
) -> Page[UserOut]:
    limit = max(1, min(limit, 200))
    q = select(User).where(User.workspace_id == principal.workspace_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(User.created_at).limit(limit).offset(offset))
    return Page(items=[user_out(u) for u in rows], total=total, limit=limit, offset=offset)


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(
    body: UserCreate, request: Request, db: DB, principal: Annotated[Principal, Depends(require("users:manage"))]
) -> UserOut:
    if db.scalar(select(User).where(User.email == body.email.lower())):
        raise Conflict("A user with this email already exists")
    role = get_system_role(db, body.role)
    user = User(
        workspace_id=principal.workspace_id, email=body.email.lower(), display_name=body.display_name,
        password_hash=hash_password(body.password), role_id=role.id, status="active",
    )
    db.add(user)
    db.flush()
    db.refresh(user)
    audit.record(
        db, action="user.create", outcome="success", actor_type="user", actor_id=principal.user_id,
        workspace_id=principal.workspace_id, resource_type="user", resource_id=user.id,
        details={"role": body.role}, ip=client_ip(request),
    )
    return user_out(user)


@router.get("/users/me", response_model=MeOut)
def get_me(principal: CurrentPrincipal, db: DB) -> MeOut:
    return me_out(db.get(User, principal.user_id))


@router.patch("/users/me", response_model=MeOut)
def update_me(body: ProfileUpdate, principal: CurrentPrincipal, db: DB) -> MeOut:
    user = db.get(User, principal.user_id)
    if body.display_name is not None:
        user.display_name = body.display_name
    if body.preferences is not None:
        user.preferences = body.preferences
    db.flush()
    return me_out(user)


@router.post("/users/me/password", status_code=204)
def change_password(body: PasswordChange, request: Request, principal: CurrentPrincipal, db: DB) -> Response:
    user = db.get(User, principal.user_id)
    if not user.password_hash or not verify_password(body.current_password, user.password_hash):
        raise Unauthorized("Current password is incorrect", code="reauth_failed")
    user.password_hash = hash_password(body.new_password)
    revoked = auth_service.revoke_all_sessions(db, user.id, except_session=principal.session_id)
    audit.record(
        db, action="user.password_change", outcome="success", actor_type="user", actor_id=user.id,
        workspace_id=user.workspace_id, resource_type="user", resource_id=user.id,
        details={"other_sessions_revoked": revoked}, ip=client_ip(request),
    )
    return Response(status_code=204)


@router.get("/users/me/sessions", response_model=list[SessionOut])
def my_sessions(principal: CurrentPrincipal, db: DB) -> list[SessionOut]:
    rows = db.scalars(
        select(AuthSession)
        .where(AuthSession.user_id == principal.user_id, AuthSession.revoked_at.is_(None))
        .order_by(AuthSession.last_used_at.desc())
    )
    return [
        SessionOut.model_validate(s).model_copy(update={"current": s.id == principal.session_id}) for s in rows
    ]


@router.delete("/users/me/sessions/{session_id}", status_code=204)
def revoke_my_session(session_id: uuid.UUID, principal: CurrentPrincipal, db: DB) -> Response:
    sess = db.get(AuthSession, session_id)
    if sess is None or sess.user_id != principal.user_id:
        raise NotFound("Session not found")
    auth_service.revoke_session(db, session_id)
    return Response(status_code=204)


@router.get("/users/{user_id}", response_model=UserOut)
def get_user(user_id: uuid.UUID, db: DB, principal: Annotated[Principal, Depends(require("users:read"))]) -> UserOut:
    return user_out(_get_user_in_workspace(db, principal, user_id))


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    request: Request,
    db: DB,
    principal: Annotated[Principal, Depends(require("users:manage"))],
) -> UserOut:
    user = _get_user_in_workspace(db, principal, user_id)
    changes: dict = {}
    demoting_owner = body.role is not None and user.role.name == "owner" and body.role != "owner"
    disabling_owner = body.status == "disabled" and user.role.name == "owner"
    if (demoting_owner or disabling_owner) and _owner_count(db, principal.workspace_id) <= 1:
        raise AppError("A workspace must keep at least one active owner", code="last_owner", status_code=409)
    if body.display_name is not None:
        user.display_name = body.display_name
        changes["display_name"] = True
    if body.role is not None and body.role != user.role.name:
        changes["role"] = {"from": user.role.name, "to": body.role}
        user.role_id = get_system_role(db, body.role).id
    if body.status is not None and body.status != user.status:
        changes["status"] = {"from": user.status, "to": body.status}
        user.status = body.status
        if body.status == "disabled":
            auth_service.revoke_all_sessions(db, user.id)
    db.flush()
    db.refresh(user)
    audit.record(
        db, action="user.update", outcome="success", actor_type="user", actor_id=principal.user_id,
        workspace_id=principal.workspace_id, resource_type="user", resource_id=user.id, details=changes,
        ip=client_ip(request),
    )
    return user_out(user)
