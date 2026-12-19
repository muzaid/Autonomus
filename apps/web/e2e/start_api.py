"""Start a throwaway NEXUS API for the end-to-end suite: fresh database, real migrations, the e2e
stub model and SMTP sink. Run with the API's Python (see playwright.config.ts).

Production-like mode (optional):
  E2E_DATABASE_URL  PostgreSQL server URL (any database); a fresh `nexus_e2e` database is created on it
  E2E_REDIS_URL     Redis for shared rate limiting
  E2E_SEPARATE_WORKER=1  run `python -m nexus.worker` as its own process instead of inside the API
"""

import os
import secrets
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
API = os.path.normpath(os.path.join(HERE, "..", "..", "api"))
OUT = os.path.join(HERE, ".out")
os.makedirs(OUT, exist_ok=True)
DB = os.path.join(OUT, "e2e.db")
for suffix in ("", "-wal", "-shm"):
    if os.path.exists(DB + suffix):
        os.remove(DB + suffix)
db_url = "sqlite:///" + DB.replace("\\", "/")
if os.environ.get("E2E_DATABASE_URL"):
    sys.path.insert(0, API)
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    admin = create_engine(os.environ["E2E_DATABASE_URL"], isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS nexus_e2e WITH (FORCE)"))
        c.execute(text("CREATE DATABASE nexus_e2e"))
    admin.dispose()
    db_url = make_url(os.environ["E2E_DATABASE_URL"]).set(database="nexus_e2e").render_as_string(hide_password=False)
separate_worker = os.environ.get("E2E_SEPARATE_WORKER") == "1"

env = {
    **os.environ,
    "NEXUS_ENVIRONMENT": "development",
    "NEXUS_DATABASE_URL": db_url,
    "NEXUS_JWT_SECRET": secrets.token_urlsafe(48),
    "NEXUS_CORS_ORIGINS": '["http://127.0.0.1:3100"]',
    "NEXUS_LLM_PROVIDER": "local",
    "NEXUS_LOCAL_MODEL_BASE_URL": "http://127.0.0.1:8799/v1",
    "NEXUS_LOCAL_MODEL": "e2e-stub",
    "NEXUS_ANTHROPIC_API_KEY": "",
    "NEXUS_OPENAI_API_KEY": "",
    "NEXUS_SMTP_HOST": "127.0.0.1",
    "NEXUS_SMTP_PORT": "2599",
    "NEXUS_SMTP_FROM": "nexus-e2e@example.com",
    "NEXUS_SMTP_STARTTLS": "false",
    "NEXUS_EMBEDDED_WORKER": "false" if separate_worker else "true",
    "NEXUS_WORKER_POLL_SECONDS": "0.3",
    "NEXUS_LOGIN_RATE_LIMIT": "200",
    "NEXUS_REDIS_URL": os.environ.get("E2E_REDIS_URL", ""),
}
subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=API, env=env, check=True)
worker = subprocess.Popen([sys.executable, "-m", "nexus.worker"], cwd=API, env=env) if separate_worker else None
# Environment variables override apps/api/.env, so the developer's own settings don't leak in.
code = subprocess.call([sys.executable, "-m", "uvicorn", "nexus.main:app", "--host", "127.0.0.1", "--port", "8100",
                        "--no-access-log"],
                       cwd=API, env=env)
if worker is not None:
    worker.terminate()
sys.exit(code)
