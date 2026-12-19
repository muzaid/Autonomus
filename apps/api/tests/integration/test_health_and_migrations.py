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
