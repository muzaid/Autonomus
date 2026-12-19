"""Permission catalog and system role definitions.

Roles and permissions are defined in code and synchronised into the database on startup.
No API endpoint can grant permissions outside this catalog, and agents have no route to it.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.models import Permission, Role

PERMISSIONS: dict[str, str] = {
    "workspace:manage": "Change workspace settings",
    "users:read": "List users in the workspace",
    "users:manage": "Create, disable and change roles of users",
    "audit:read": "Read the audit trail",
    "policy:manage": "Change approval and retention policies",
    "chat:use": "Use chat and conversations",
    "voice:use": "Use voice sessions",
    "goals:read": "View goals and projects",
    "goals:write": "Create and control goals and projects",
    "tasks:read": "View tasks and their timelines",
    "tasks:write": "Retry and cancel tasks",
    "agents:read": "View agents and the agent map",
    "agents:manage": "Enable, disable and configure agents",
    "approvals:read": "View approval requests",
    "approvals:decide": "Approve or reject sensitive actions",
    "memory:read": "Search and read memory",
    "memory:write": "Create, edit, export and delete memory",
    "knowledge:write": "Upload knowledge documents",
    "integrations:read": "View integrations",
    "integrations:manage": "Configure and revoke integrations",
    "business:read": "View the Business Hub (profile, KPIs, pipeline, reports)",
    "business:write": "Record KPI values and add or move deals",
    "business:manage": "Edit the business profile, define KPIs and delete business records",
    "nodes:read": "View local nodes",
    "nodes:manage": "Enroll, revoke and scope local nodes",
    # Tool permissions: an agent may use a tool only if the human who owns the goal holds these.
    "tools:web": "Let agents read public web pages and run web searches for your goals",
    "tools:connected_read": "Let agents read data from connected services (e.g. GitHub issues)",
    "tools:drafts": "Let agents save drafts to the workspace",
    "tools:send_external": "Let agents send external messages (always needs approval)",
    "tools:destructive": "Let agents delete records (needs approval and re-authentication)",
    "tools:local_read": "Let agents list and read files in folders granted to a local node",
    "tools:local_write": "Let agents create new files in writable folders granted to a local node",
    "tools:local_code": "Let agents run code in a local node's offline sandbox (always needs approval)",
    "system:kill_switch": "Pause all agent activity in the workspace",
}

_ALL = set(PERMISSIONS)
_MEMBER = {
    "chat:use",
    "voice:use",
    "goals:read",
    "goals:write",
    "tasks:read",
    "agents:read",
    "approvals:read",
    "memory:read",
    "memory:write",
    "knowledge:write",
    "integrations:read",
    "nodes:read",
    "business:read",
    "business:write",
    "tools:web",
    "tools:drafts",
    "tools:connected_read",
}
_OPERATOR = _MEMBER | {"tasks:write", "approvals:decide", "users:read", "audit:read", "tools:send_external",
                       "system:kill_switch", "tools:local_read", "tools:local_write",
                       "business:manage"}

SYSTEM_ROLES: dict[str, tuple[str, set[str]]] = {
    "owner": ("Owner / super admin: full workspace control", _ALL),
    "operator": ("Create goals, monitor tasks, approve actions", _OPERATOR),
    "member": ("Analyst / member: create requests, view reports; cannot approve", _MEMBER),
}


def sync_rbac(db: Session) -> None:
    """Idempotently upsert the permission catalog and system roles."""
    existing = {p.code: p for p in db.scalars(select(Permission))}
    for code, desc in PERMISSIONS.items():
        if code not in existing:
            existing[code] = Permission(code=code, description=desc)
            db.add(existing[code])
        else:
            existing[code].description = desc
    db.flush()
    for name, (desc, perms) in SYSTEM_ROLES.items():
        role = db.scalar(select(Role).where(Role.workspace_id.is_(None), Role.name == name))
        if role is None:
            role = Role(name=name, description=desc, is_system=True, workspace_id=None)
            db.add(role)
        role.description = desc
        role.permissions = [existing[c] for c in sorted(perms)]
    db.flush()


def get_system_role(db: Session, name: str) -> Role:
    role = db.scalar(select(Role).where(Role.workspace_id.is_(None), Role.name == name))
    if role is None:
        raise LookupError(f"system role {name!r} missing; run sync_rbac")
    return role


def role_permission_codes(role: Role) -> set[str]:
    return {p.code for p in role.permissions}
