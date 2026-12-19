from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from nexus.db.base import Base
from nexus.db.session import make_engine


def test_liveness(client):
    r = client.get("/health/live")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-request-id"]


def test_readiness_reports_components(client, monkeypatch):
    from nexus.core.config import get_settings

    monkeypatch.setattr(get_settings(), "anthropic_api_key", None)
    monkeypatch.setattr(get_settings(), "openai_api_key", None)
    monkeypatch.setattr(get_settings(), "local_model_base_url", None)
    body = client.get("/api/v1/system/health/ready").json()
    assert body["status"] == "ok"
    assert body["components"]["database"]["status"] == "ok"
    assert body["components"]["redis"]["status"] == "not_configured"
    assert body["components"]["llm"]["status"] == "not_configured"


def test_request_id_is_propagated(client):
    r = client.get("/health/live", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"


def test_error_envelope_shape(client):
    r = client.get("/api/v1/does-not-exist")
    assert r.status_code == 404
    assert set(r.json()["error"]) == {"code", "message", "details", "request_id"}


def test_migrations_match_models(db_url):
    """No drift between the Alembic migration chain and the SQLAlchemy models."""
    engine = make_engine(db_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == [], diff


def test_openapi_documents_v1_endpoints(client):
    paths = client.get("/api/v1/openapi.json").json()["paths"]
    for p in ("/api/v1/auth/login", "/api/v1/users", "/api/v1/audit/events", "/api/v1/system/health/ready"):
        assert p in paths


def test_api_timestamps_are_timezone_aware(client, owner):
    """SQLite drops offsets; the API must still emit UTC offsets so browsers don't misread local time."""
    from tests.conftest import bearer

    me = client.get("/api/v1/users/me", headers=bearer(owner["access_token"])).json()
    assert me["created_at"].endswith(("+00:00", "Z")), me["created_at"]
    sessions = client.get("/api/v1/users/me/sessions", headers=bearer(owner["access_token"])).json()
    assert sessions[0]["expires_at"].endswith(("+00:00", "Z"))


def test_sqlite_migrations_keep_existing_rows(tmp_path):
    """On SQLite, Alembic rebuilds a table to add a column. With foreign keys on, dropping the old
    table used to cascade-delete every row referencing it (tasks, approvals, ...). Upgrading over
    existing data must keep it."""
    import os
    import uuid as _uuid

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    from tests.conftest import API_DIR

    url = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    cfg = Config(os.path.join(API_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(API_DIR, "migrations"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "0005")  # before goals gained automation_id
    ids = {k: _uuid.uuid4().hex for k in ("ws", "role", "user", "goal", "task")}
    eng = create_engine(url)

    def insert(c, table: str, values: dict) -> None:
        """Insert a row, filling any other NOT NULL column without a default from its type."""
        row = dict(values)
        for _, name, typ, notnull, default, pk in c.execute(text(f"PRAGMA table_info({table})")).fetchall():
            if name in row or not notnull or default is not None or pk:
                continue
            t = (typ or "").upper()
            row[name] = (0 if any(x in t for x in ("INT", "BOOL", "FLOAT", "REAL", "NUM"))
                         else "2026-01-01 00:00:00" if any(x in t for x in ("DATE", "TIME"))
                         else "{}" if "JSON" in t else "x")
        cols = ", ".join(row)
        c.execute(text(f"INSERT INTO {table} ({cols}) VALUES ({', '.join(':' + k for k in row)})"), row)

    with eng.begin() as c:
        insert(c, "workspaces", {"id": ids["ws"], "name": "W"})
        insert(c, "roles", {"id": ids["role"], "name": "owner"})
        insert(c, "users", {"id": ids["user"], "workspace_id": ids["ws"], "email": "a@b.c", "role_id": ids["role"]})
        insert(c, "goals", {"id": ids["goal"], "workspace_id": ids["ws"], "owner_id": ids["user"], "status": "verified"})
        insert(c, "tasks", {"id": ids["task"], "workspace_id": ids["ws"], "goal_id": ids["goal"], "status": "verified"})
    eng.dispose()
    command.upgrade(cfg, "head")
    eng = create_engine(url)
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM tasks")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM goals")).scalar() == 1
        assert c.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    eng.dispose()
