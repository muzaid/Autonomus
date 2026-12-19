import pytest
from sqlalchemy import select

from nexus.db.session import SessionLocal
from nexus.models import AuditLog, ImmutableRecordError
from tests.conftest import CSRF, STRONG_PW, bearer


def _create_user(client, token, email, role):
    r = client.post(
        "/api/v1/users",
        json={"email": email, "display_name": email.split("@")[0], "password": STRONG_PW, "role": role},
        headers=bearer(token),
    )
    assert r.status_code == 201, r.text
    return r.json()


def _login(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": STRONG_PW}, headers=CSRF)
    client.cookies.clear()
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_member_cannot_manage_users_or_read_audit(client, owner):
    _create_user(client, owner["access_token"], "member@example.com", "member")
    tok = _login(client, "member@example.com")
    r = client.post(
        "/api/v1/users",
        json={"email": "x@example.com", "display_name": "x", "password": STRONG_PW, "role": "owner"},
        headers=bearer(tok),
    )
    assert r.status_code == 403
    assert client.get("/api/v1/audit/events", headers=bearer(tok)).status_code == 403
    me = client.get("/api/v1/auth/me", headers=bearer(tok)).json()
    assert "approvals:decide" not in me["permissions"]  # members cannot approve by default


def test_member_cannot_escalate_own_role(client, owner):
    member = _create_user(client, owner["access_token"], "member@example.com", "member")
    tok = _login(client, "member@example.com")
    r = client.patch(f"/api/v1/users/{member['id']}", json={"role": "owner"}, headers=bearer(tok))
    assert r.status_code == 403
    # Self-service profile update ignores role fields entirely.
    r = client.patch("/api/v1/users/me", json={"display_name": "m", "role": "owner"}, headers=bearer(tok))
    assert r.status_code == 200 and r.json()["role"] == "member"


def test_denied_authorization_is_audited(client, owner):
    _create_user(client, owner["access_token"], "member@example.com", "member")
    tok = _login(client, "member@example.com")
    client.get("/api/v1/audit/events", headers=bearer(tok))
    events = client.get("/api/v1/audit/events?action=authz.denied", headers=bearer(owner["access_token"])).json()
    assert events["total"] == 1
    assert events["items"][0]["details"]["missing"] == ["audit:read"]


def test_role_change_takes_effect_immediately(client, owner):
    member = _create_user(client, owner["access_token"], "op@example.com", "member")
    tok = _login(client, "op@example.com")
    assert client.get("/api/v1/audit/events", headers=bearer(tok)).status_code == 403
    r = client.patch(f"/api/v1/users/{member['id']}", json={"role": "operator"}, headers=bearer(owner["access_token"]))
    assert r.status_code == 200
    assert client.get("/api/v1/audit/events", headers=bearer(tok)).status_code == 200


def test_disabling_user_revokes_their_sessions(client, owner):
    member = _create_user(client, owner["access_token"], "member@example.com", "member")
    tok = _login(client, "member@example.com")
    client.patch(f"/api/v1/users/{member['id']}", json={"status": "disabled"}, headers=bearer(owner["access_token"]))
    assert client.get("/api/v1/auth/me", headers=bearer(tok)).status_code == 401
    r = client.post("/api/v1/auth/login", json={"email": "member@example.com", "password": STRONG_PW}, headers=CSRF)
    assert r.status_code == 401


def test_last_owner_cannot_be_demoted(client, owner):
    r = client.patch(
        f"/api/v1/users/{owner['user']['id']}", json={"role": "member"}, headers=bearer(owner["access_token"])
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "last_owner"


def test_tenant_isolation(client, owner):
    """A user in workspace B can never see users or audit events from workspace A."""
    from nexus.models import User, Workspace
    from nexus.core.security import hash_password
    from nexus.services.rbac import get_system_role

    db = SessionLocal()
    ws_b = Workspace(name="Other Co", settings={})
    db.add(ws_b)
    db.flush()
    db.add(User(workspace_id=ws_b.id, email="b@other.com", display_name="B", password_hash=hash_password(STRONG_PW),
                role_id=get_system_role(db, "owner").id, status="active"))
    db.commit()
    db.close()

    tok_b = _login(client, "b@other.com")
    users_b = client.get("/api/v1/users", headers=bearer(tok_b)).json()
    assert [u["email"] for u in users_b["items"]] == ["b@other.com"]
    # Direct object reference to workspace A's owner returns 404, not the record.
    assert client.get(f"/api/v1/users/{owner['user']['id']}", headers=bearer(tok_b)).status_code == 404
    assert client.patch(
        f"/api/v1/users/{owner['user']['id']}", json={"status": "disabled"}, headers=bearer(tok_b)
    ).status_code == 404
    events_b = client.get("/api/v1/audit/events", headers=bearer(tok_b)).json()
    assert all(e["action"] != "workspace.bootstrap" for e in events_b["items"])


def test_audit_log_is_append_only(client, owner):
    db = SessionLocal()
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "workspace.bootstrap"))
    assert entry is not None
    entry.outcome = "tampered"
    with pytest.raises(ImmutableRecordError):
        db.flush()
    db.rollback()
    db.delete(entry)
    with pytest.raises(ImmutableRecordError):
        db.flush()
    db.rollback()
    db.close()


def test_sensitive_values_never_returned(client, owner):
    users = client.get("/api/v1/users", headers=bearer(owner["access_token"]))
    assert "password_hash" not in users.text and "$2b$" not in users.text
    events = client.get("/api/v1/audit/events", headers=bearer(owner["access_token"]))
    assert STRONG_PW not in events.text
    health = client.get("/health/ready").text
    assert "sk-" not in health


def test_postgres_trigger_blocks_raw_sql_changes_to_the_audit_trail(client, owner, fake_llm):
    """Below the ORM: even raw SQL can't edit or delete audit and task-event rows on PostgreSQL."""
    import pytest
    from sqlalchemy import text

    from nexus.db.session import get_engine

    engine = get_engine()
    if engine.dialect.name != "postgresql":
        pytest.skip("the append-only trigger exists only on PostgreSQL (SQLite relies on the ORM guard)")
    r = client.post("/api/v1/goals", json={"title": "t", "objective": "o"}, headers=bearer(owner["access_token"]))
    assert r.status_code == 201  # creates task events as well as audit entries
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM task_events")).scalar() > 0
    for sql in ("UPDATE audit_logs SET outcome = 'tampered'", "DELETE FROM audit_logs",
                "UPDATE task_events SET event_type = 'x'", "DELETE FROM task_events"):
        with engine.connect() as c, pytest.raises(Exception, match="append-only"):
            c.execute(text(sql))
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM audit_logs WHERE outcome = 'tampered'")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM audit_logs")).scalar() > 0
