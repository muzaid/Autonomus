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


@pytest.fixture()
def db_url(tmp_path) -> str:
    url = f"sqlite:///{(tmp_path / 'nexus.db').as_posix()}"
    migrate(url)  # tests always run against the real migrations, not create_all
    return url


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
