from __future__ import annotations

from nexus.models import User
from nexus.schemas.identity import MeOut, UserOut, WorkspaceOut
from nexus.services.rbac import role_permission_codes


def user_out(u: User) -> UserOut:
    return UserOut(
        id=u.id, email=u.email, display_name=u.display_name, role=u.role.name, status=u.status,
        created_at=u.created_at, last_login_at=u.last_login_at,
    )


def task_out(db, t):
    from sqlalchemy import select

    from nexus.models import TaskDependency
    from nexus.schemas.work import TaskOut

    deps = list(db.scalars(select(TaskDependency.depends_on_task_id).where(TaskDependency.task_id == t.id)))
    return TaskOut.model_validate(t).model_copy(update={"depends_on": deps})


def me_out(u: User) -> MeOut:
    return MeOut(
        **user_out(u).model_dump(),
        workspace=WorkspaceOut.model_validate(u.workspace),
        permissions=sorted(role_permission_codes(u.role)),
    )
