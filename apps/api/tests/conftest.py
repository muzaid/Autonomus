from __future__ import annotations

import os

os.environ["NEXUS_ENVIRONMENT"] = "test"
os.environ["NEXUS_JWT_SECRET"] = "test-secret-" + "x" * 40
os.environ["NEXUS_LOGIN_RATE_LIMIT"] = "1000"
os.environ.pop("NEXUS_REDIS_URL", None)
os.environ.pop("NEXUS_BOOTSTRAP_TOKEN", None)
for _k in ("NEXUS_ANTHROPIC_API_KEY", "NEXUS_OPENAI_API_KEY", "NEXUS_LOCAL_MODEL_BASE_URL"):
    os.environ[_k] = ""  # also overrides any value in a local .env file

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from nexus.core.ratelimit import get_rate_limiter
from nexus.db.session import make_engine, set_engine

API_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSRF = {"X-Requested-With": "nexus"}
STRONG_PW = "Correct-Horse-42-battery"


def migrate(url: str) -> None:
    cfg = Config(os.path.join(API_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(API_DIR, "migrations"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")


PG_URL = os.environ.get("NEXUS_TEST_DATABASE_URL", "")  # e.g. postgresql+psycopg://user:pw@127.0.0.1:5432/postgres


def _pg_admin():
    from sqlalchemy import create_engine

    return create_engine(PG_URL, isolation_level="AUTOCOMMIT")


@pytest.fixture(scope="session")
def _pg_template():
    """PostgreSQL mode: migrate one template database; each test clones it (fast, fully isolated)."""
    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    admin = _pg_admin()
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS nexus_test_template"))
        c.execute(text("CREATE DATABASE nexus_test_template"))
    url = make_url(PG_URL).set(database="nexus_test_template").render_as_string(hide_password=False)
    migrate(url)
    from sqlalchemy import create_engine

    create_engine(url).dispose()
    yield
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS nexus_test_template WITH (FORCE)"))
    admin.dispose()


@pytest.fixture()
def db_url(tmp_path, request) -> str:
    if not PG_URL:
        url = f"sqlite:///{(tmp_path / 'nexus.db').as_posix()}"
        migrate(url)  # tests always run against the real migrations, not create_all
        yield url
        return
    import uuid as _uuid

    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    request.getfixturevalue("_pg_template")
    name = f"nexus_test_{_uuid.uuid4().hex[:12]}"
    admin = _pg_admin()
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}" TEMPLATE nexus_test_template'))
    yield make_url(PG_URL).set(database=name).render_as_string(hide_password=False)
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture()
def client(db_url):
    engine = make_engine(db_url)
    set_engine(engine)
    get_rate_limiter().reset()
    from nexus.main import create_app

    with TestClient(create_app()) as c:
        yield c
    engine.dispose()


def bootstrap(client: TestClient, email="owner@example.com", workspace="Acme") -> dict:
    r = client.post(
        "/api/v1/auth/bootstrap",
        json={"workspace_name": workspace, "email": email, "display_name": "Owner", "password": STRONG_PW},
        headers=CSRF,
    )
    assert r.status_code == 201, r.text
    return r.json()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def owner(client) -> dict:
    data = bootstrap(client)
    client.cookies.clear()  # tests choose bearer or cookie auth explicitly
    return data


@pytest.fixture()
def fake_llm():
    from nexus.ai.providers import set_provider_factory
    from tests.fakes import FakeProvider

    fake = FakeProvider()
    set_provider_factory(lambda name=None: fake)
    yield fake
    set_provider_factory(None)


@pytest.fixture()
def worker(client):
    """A worker bound to the test database; call worker.run_until_idle() to process tasks synchronously."""
    from nexus.worker import Worker

    w = Worker(max_parallel=1, poll_seconds=0)
    yield w
    w._pool.shutdown(wait=False)


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    # Retries become immediately runnable so tests stay fast and deterministic.
    monkeypatch.setattr("nexus.tasks.engine.backoff_seconds", lambda attempt, **_: 0.0)
