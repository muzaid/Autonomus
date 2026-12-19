from __future__ import annotations

import time

from fastapi import APIRouter, Response
from sqlalchemy import text

from nexus import __version__
from nexus.core.config import get_settings
from nexus.db.session import get_engine
from nexus.schemas.common import ComponentHealth, HealthOut

router = APIRouter(tags=["health"])


def _check_db() -> ComponentHealth:
    start = time.perf_counter()
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return ComponentHealth(status="ok", latency_ms=round((time.perf_counter() - start) * 1000, 2))
    except Exception as exc:
        return ComponentHealth(status="down", detail=type(exc).__name__)


def _check_redis() -> ComponentHealth:
    url = get_settings().redis_url
    if not url:
        return ComponentHealth(status="not_configured", detail="NEXUS_REDIS_URL not set")
    start = time.perf_counter()
    try:
        import redis

        redis.Redis.from_url(url, socket_timeout=1).ping()
        return ComponentHealth(status="ok", latency_ms=round((time.perf_counter() - start) * 1000, 2))
    except Exception as exc:
        return ComponentHealth(status="down", detail=type(exc).__name__)


def _llm_providers() -> ComponentHealth:
    from nexus.ai.providers import configured_providers

    configured = configured_providers(get_settings())
    if not configured:
        return ComponentHealth(status="not_configured", detail="No LLM provider credentials configured")
    return ComponentHealth(status="ok", detail="configured: " + ", ".join(configured))


@router.get("/health/live", summary="Liveness probe")
def live() -> dict:
    return {"status": "ok"}


@router.get("/health/ready", response_model=HealthOut, summary="Readiness probe with dependency checks")
def ready(response: Response) -> HealthOut:
    s = get_settings()
    components = {"database": _check_db(), "redis": _check_redis(), "llm": _llm_providers()}
    if components["database"].status != "ok":
        overall = "down"
        response.status_code = 503
    elif any(c.status == "down" for c in components.values()):
        overall = "degraded"
    else:
        overall = "ok"
    return HealthOut(status=overall, version=__version__, environment=s.environment, components=components)
