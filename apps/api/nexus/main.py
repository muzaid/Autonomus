"""FastAPI application factory."""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from nexus import __version__
from nexus.api.routes import (
    agents, approvals, audit, auth, automations, business, conversations, goals, health, integrations, knowledge, nodes,
    tasks, users, voice, ws,
)
from nexus.core.config import get_settings
from nexus.core import metrics
from nexus.core.errors import NotFound, Unauthorized, install_error_handlers
from nexus.core.security import constant_time_equals
from nexus.core.logging import configure_logging, request_id_var
from nexus.db.session import SessionLocal
from sqlalchemy import select

from nexus.agents.registry import sync_agents
from nexus.models import Workspace
from nexus.services.rbac import sync_rbac
from nexus.tools.registry import sync_tools

log = logging.getLogger("nexus.http")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Schema is managed exclusively by Alembic; startup only syncs the code-defined RBAC catalog.
    db = SessionLocal()
    try:
        sync_rbac(db)
        sync_tools(db)
        for ws_id in db.scalars(select(Workspace.id)):
            sync_agents(db, ws_id)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("startup_rbac_sync_failed (did you run `alembic upgrade head`?)")
        raise
    finally:
        db.close()
    s = get_settings()
    worker = None
    if s.embedded_worker and s.environment != "test":
        from nexus.worker import Worker

        worker = Worker()
        worker.start_background()
    log.info("nexus_started", extra={"version": __version__, "environment": s.environment,
                                     "embedded_worker": worker is not None})
    yield
    if worker:
        worker.stop()


def create_app() -> FastAPI:
    s = get_settings()
    configure_logging(s.log_level)
    app = FastAPI(
        title="NEXUS AI API",
        version=__version__,
        description="Autonomous AI platform API. All endpoints under /api/v1 require authentication "
        "unless marked otherwise.",
        lifespan=lifespan,
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    install_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Requested-With", "X-Request-ID"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        rid = rid[:64]
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        metrics.observe(request.method, metrics.route_label(request.scope), response.status_code,
                        time.perf_counter() - start)
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers.setdefault("Cache-Control", "no-store")
        log.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                "request_id": rid,
            },
        )
        return response

    app.include_router(health.router)
    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(health.router, prefix="/system")
    v1.include_router(auth.router)
    v1.include_router(users.router)
    v1.include_router(audit.router)
    v1.include_router(goals.router)
    v1.include_router(tasks.router)
    v1.include_router(agents.router)
    v1.include_router(conversations.router)
    v1.include_router(approvals.router)
    v1.include_router(knowledge.router)
    v1.include_router(voice.router)
    v1.include_router(nodes.router)
    v1.include_router(integrations.router)
    v1.include_router(automations.router)
    v1.include_router(business.router)
    v1.include_router(ws.router)
    app.include_router(v1)

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics(request: Request) -> Response:
        token = get_settings().metrics_token
        if not token:
            raise NotFound("Not Found")  # metrics are off unless NEXUS_METRICS_TOKEN is set
        sent = request.headers.get("authorization", "")
        if not (sent.lower().startswith("bearer ") and constant_time_equals(sent[7:].strip(), token)):
            raise Unauthorized("Metrics need the configured bearer token")
        return Response(metrics.render(), media_type="text/plain; version=0.0.4")
    return app


app = create_app()
