"""Local nodes: admin management (user auth) and the device protocol (signed requests).

Device requests carry no bearer token. Each one is signed with the device's Ed25519 key over
method, path, timestamp, nonce and body hash; the server checks the clock skew, rejects reused
nonces and refuses revoked or quarantined devices.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexus.api.deps import DB, client_ip, require
from nexus.core import node_crypto
from nexus.core.config import get_settings
from nexus.core.errors import AppError, Forbidden, Unauthorized
from nexus.core.ratelimit import get_rate_limiter
from nexus.db.base import utcnow
from nexus.db.session import get_db
from nexus.models import JobLease, LocalNode, NodeRequestNonce
from nexus.nodes import service as svc
from nexus.schemas.common import Page
from nexus.services import audit
from nexus.services.auth import Principal
from nexus.tasks.engine import aware
from nexus.tools.local_tools import CAPABILITIES, ROOT_NAME

router = APIRouter(prefix="/local-nodes", tags=["local nodes"])

_NONCE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


# ---------------------------------------------------------------- schemas

class RootOffer(BaseModel):
    name: str = Field(pattern=ROOT_NAME)
    path: str = Field(min_length=1, max_length=500)
    writable: bool = False


class RootGrant(BaseModel):
    name: str = Field(pattern=ROOT_NAME)
    writable: bool = False


def _caps(v: list[str]) -> list[str]:
    bad = [c for c in v if c not in CAPABILITIES]
    if bad:
        raise ValueError(f"unknown capabilities: {', '.join(bad)}")
    return v


class PairingCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class ApproveBody(BaseModel):
    fingerprint: str = Field(min_length=10, max_length=64)
    capabilities: list[str] = Field(default_factory=list, max_length=10)
    roots: list[RootGrant] = Field(default_factory=list, max_length=20)
    password: str | None = None
    _v = field_validator("capabilities")(_caps)


class ScopeBody(BaseModel):
    capabilities: list[str] = Field(default_factory=list, max_length=10)
    roots: list[RootGrant] = Field(default_factory=list, max_length=20)
    password: str | None = None
    _v = field_validator("capabilities")(_caps)


class StatusBody(BaseModel):
    reason: str | None = Field(default=None, max_length=500)
    password: str | None = None


class RegisterBody(BaseModel):
    code: str = Field(min_length=12, max_length=20)
    public_key: str = Field(min_length=40, max_length=60)
    proof: str = Field(min_length=80, max_length=100)
    platform: str | None = Field(default=None, max_length=100)
    agent_version: str | None = Field(default=None, max_length=40)
    capabilities: list[str] = Field(default_factory=list, max_length=10)
    roots: list[RootOffer] = Field(default_factory=list, max_length=20)


class HeartbeatBody(BaseModel):
    agent_version: str | None = Field(default=None, max_length=40)
    capabilities: list[str] | None = Field(default=None, max_length=10)
    roots: list[RootOffer] | None = Field(default=None, max_length=20)


class ResultBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(pattern="^(succeeded|failed)$")
    result: dict[str, Any] | None = None
    error: str | None = Field(default=None, max_length=4000)
    receipt: dict[str, Any]
    receipt_signature: str = Field(min_length=80, max_length=100)


class NodeOut(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    status_reason: str | None
    online: bool
    fingerprint: str | None
    platform: str | None
    agent_version: str | None
    capabilities: list[str]
    allowed_paths: list[dict[str, Any]]
    reported_capabilities: list[str]
    reported_paths: list[dict[str, Any]]
    enrollment_expires_at: datetime | None
    registered_at: datetime | None
    approved_at: datetime | None
    last_seen_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    open_jobs: int = 0


class JobOut(BaseModel):
    id: uuid.UUID
    node_id: uuid.UUID
    task_id: uuid.UUID | None
    tool_execution_id: uuid.UUID | None
    tool: str | None
    capability: str
    args: dict[str, Any]
    status: str
    error: str | None
    has_receipt: bool
    created_at: datetime
    expires_at: datetime
    leased_at: datetime | None
    lease_expires_at: datetime | None
    finished_at: datetime | None


def node_out(db: Session, n: LocalNode) -> NodeOut:
    open_jobs = db.scalar(select(func.count()).select_from(JobLease).where(
        JobLease.node_id == n.id, JobLease.status.in_(svc.OPEN_JOB)))
    return NodeOut(
        id=n.id, name=n.name, status=n.status, status_reason=n.status_reason, online=svc.is_online(n),
        fingerprint=n.fingerprint, platform=n.platform, agent_version=n.agent_version,
        capabilities=n.capabilities or [], allowed_paths=n.allowed_paths or [],
        reported_capabilities=n.reported_capabilities or [], reported_paths=n.reported_paths or [],
        enrollment_expires_at=n.enrollment_expires_at if n.status == "pairing" else None,
        registered_at=n.registered_at, approved_at=n.approved_at, last_seen_at=n.last_seen_at,
        revoked_at=n.revoked_at, created_at=n.created_at, open_jobs=open_jobs or 0,
    )


def job_out(j: JobLease) -> JobOut:
    args = dict(j.payload.get("args") or {})
    if "content" in args:  # file contents are not echoed back to the management UI
        args["content"] = f"[{len(str(args['content']))} characters]"
    if "code" in args:
        args["code"] = str(args["code"])[:2000]
    return JobOut(id=j.id, node_id=j.node_id, task_id=j.task_id, tool_execution_id=j.tool_execution_id,
                  tool=j.payload.get("tool"), capability=j.capability, args=args, status=j.status, error=j.error,
                  has_receipt=bool(j.receipt_signature), created_at=j.created_at, expires_at=j.expires_at,
                  leased_at=j.leased_at, lease_expires_at=j.lease_expires_at, finished_at=j.finished_at)


# ---------------------------------------------------------------- admin endpoints

Reader = Annotated[Principal, Depends(require("nodes:read"))]
Manager = Annotated[Principal, Depends(require("nodes:manage"))]


@router.get("/capabilities", summary="Capability catalog and the server's job-signing public key")
def catalog(_: Reader) -> dict[str, Any]:
    pk = node_crypto.server_public_key_b64()
    return {"capabilities": [{"code": k, "description": v} for k, v in CAPABILITIES.items()],
            "server_public_key": pk, "server_fingerprint": node_crypto.fingerprint(pk)}


@router.get("", response_model=list[NodeOut])
def list_nodes(db: DB, p: Reader, include_revoked: bool = False) -> list[NodeOut]:
    q = select(LocalNode).where(LocalNode.workspace_id == p.workspace_id).order_by(LocalNode.created_at.desc())
    if not include_revoked:
        q = q.where(LocalNode.status != "revoked")
    return [node_out(db, n) for n in db.scalars(q)]


@router.post("", status_code=201, summary="Add a node: returns a one-time pairing code (shown once)")
def create_node(body: PairingCreate, db: DB, p: Manager) -> dict[str, Any]:
    node, code = svc.create_pairing(db, workspace_id=p.workspace_id, user_id=p.user_id, name=body.name)
    return {"node": node_out(db, node).model_dump(mode="json"), "pairing_code": code,
            "expires_at": node.enrollment_expires_at}


@router.get("/jobs", response_model=Page[JobOut])
def list_jobs(db: DB, p: Reader, node_id: uuid.UUID | None = None, status: str | None = None,
              limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0) -> Page[JobOut]:
    q = select(JobLease).where(JobLease.workspace_id == p.workspace_id)
    if node_id:
        q = q.where(JobLease.node_id == node_id)
    if status:
        q = q.where(JobLease.status == status)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(JobLease.created_at.desc()).limit(limit).offset(offset))
    return Page[JobOut](items=[job_out(j) for j in rows], total=total or 0, limit=limit, offset=offset)


@router.get("/{node_id}", response_model=NodeOut)
def get_node(node_id: uuid.UUID, db: DB, p: Reader) -> NodeOut:
    return node_out(db, svc.get_node(db, p.workspace_id, node_id))


@router.post("/{node_id}/approve", response_model=NodeOut, summary="Confirm a registered device and grant access")
def approve_node(node_id: uuid.UUID, body: ApproveBody, request: Request, db: DB, p: Manager) -> NodeOut:
    node = svc.get_node(db, p.workspace_id, node_id)
    svc.approve(db, node, user_id=p.user_id, fingerprint=body.fingerprint, capabilities=body.capabilities,
                roots=[r.model_dump() for r in body.roots], password=body.password, ip=client_ip(request))
    return node_out(db, node)


@router.put("/{node_id}/scope", response_model=NodeOut, summary="Change granted capabilities and folders")
def update_scope(node_id: uuid.UUID, body: ScopeBody, request: Request, db: DB, p: Manager) -> NodeOut:
    node = svc.get_node(db, p.workspace_id, node_id)
    svc.update_scope(db, node, user_id=p.user_id, capabilities=body.capabilities,
                     roots=[r.model_dump() for r in body.roots], password=body.password, ip=client_ip(request))
    return node_out(db, node)


def _status_route(action: str):
    def handler(node_id: uuid.UUID, request: Request, db: DB, p: Manager, body: StatusBody | None = None) -> NodeOut:
        node = svc.get_node(db, p.workspace_id, node_id)
        b = body or StatusBody()
        svc.set_status(db, node, action, user_id=p.user_id, reason=b.reason, password=b.password, ip=client_ip(request))
        return node_out(db, node)

    handler.__name__ = f"{action}_node"
    return handler


for _action, _summary in [("pause", "Stop handing jobs to this node (running jobs may finish)"),
                          ("resume", "Resume a paused node, or release a quarantined one (re-authentication)"),
                          ("quarantine", "Isolate the device now: cancel every lease and refuse its requests"),
                          ("revoke", "Permanently revoke the device and cancel every lease")]:
    router.post(f"/{{node_id}}/{_action}", response_model=NodeOut, summary=_summary)(_status_route(_action))


# ---------------------------------------------------------------- device protocol

async def signed_node(request: Request, db: Annotated[Session, Depends(get_db)]) -> LocalNode:
    h = request.headers
    node_id, ts, nonce, sig = (h.get("x-nexus-node", ""), h.get("x-nexus-timestamp", ""), h.get("x-nexus-nonce", ""),
                               h.get("x-nexus-signature", ""))
    try:
        node = db.get(LocalNode, uuid.UUID(node_id))
        sent = datetime.fromisoformat(ts)
    except ValueError:
        raise Unauthorized("Missing or malformed node signature headers", code="node_auth") from None
    if node is None or not node.device_public_key or node.status == "pairing":
        raise Unauthorized("Unknown node", code="node_auth")
    if aware(sent) is None or abs((utcnow() - aware(sent)).total_seconds()) > node_crypto.REQUEST_MAX_SKEW_SECONDS:
        raise Unauthorized("Request timestamp outside the allowed window; check the device clock", code="node_clock")
    if not _NONCE.match(nonce):
        raise Unauthorized("Malformed nonce", code="node_auth")
    body = await request.body()
    msg = node_crypto.request_message(request.method, request.url.path, ts, nonce, body)
    if not node_crypto.verify(node.device_public_key, msg, sig):
        audit.record_independent(action="node.signature_invalid", outcome="denied", actor_type="node",
                                 actor_id=str(node.id), workspace_id=node.workspace_id, ip=client_ip(request),
                                 details={"path": request.url.path})
        raise Unauthorized("Invalid request signature", code="node_auth")
    if db.get(NodeRequestNonce, (node.id, nonce)) is not None:
        audit.record_independent(action="node.replay_rejected", outcome="denied", actor_type="node",
                                 actor_id=str(node.id), workspace_id=node.workspace_id, ip=client_ip(request),
                                 details={"path": request.url.path})
        raise Unauthorized("This request was already used (replay rejected)", code="node_replay")
    db.add(NodeRequestNonce(node_id=node.id, nonce=nonce, created_at=utcnow()))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Unauthorized("This request was already used (replay rejected)", code="node_replay") from None
    if node.status in ("revoked", "quarantined"):
        db.commit()  # keep the nonce: a revoked device cannot replay this request later either
        raise Forbidden(f"This device has been {node.status} by an administrator", code=f"node_{node.status}")
    return node


Device = Annotated[LocalNode, Depends(signed_node)]


@router.post("/register", status_code=201, summary="Device: register with a one-time pairing code")
def register(body: RegisterBody, request: Request, db: DB) -> dict[str, Any]:
    s = get_settings()
    get_rate_limiter().hit(f"node-register:{client_ip(request)}", limit=s.login_rate_limit,
                           window_seconds=s.login_rate_window_seconds)
    node = svc.register(db, code=body.code, public_key=body.public_key, proof=body.proof, platform=body.platform,
                        agent_version=body.agent_version, capabilities=body.capabilities,
                        roots=[r.model_dump() for r in body.roots], ip=client_ip(request))
    pk = node_crypto.server_public_key_b64()
    return {"node_id": str(node.id), "name": node.name, "status": node.status, "fingerprint": node.fingerprint,
            "server_public_key": pk, "server_fingerprint": node_crypto.fingerprint(pk)}


@router.post("/heartbeat", summary="Device: report liveness and capabilities; learn current status and grants")
def heartbeat(body: HeartbeatBody, db: DB, node: Device) -> dict[str, Any]:
    return svc.heartbeat(db, node, agent_version=body.agent_version, capabilities=body.capabilities,
                         roots=[r.model_dump() for r in body.roots] if body.roots is not None else None)


@router.post("/jobs/claim", summary="Device: lease the next signed job, if any")
def claim(db: DB, node: Device, response: Response) -> dict[str, Any]:
    node.last_seen_at = utcnow()
    job = svc.claim(db, node)
    if job is None:
        return {"job": None, **svc.device_view(node)}
    return {"job": job.payload, "signature": job.signature, "lease_expires_at": job.lease_expires_at,
            **svc.device_view(node)}


@router.post("/jobs/{job_id}/result", summary="Device: submit a signed job result")
def submit_result(job_id: uuid.UUID, body: ResultBody, db: DB, node: Device) -> dict[str, Any]:
    node.last_seen_at = utcnow()
    try:
        job = svc.submit_result(db, node, job_id, status=body.status, result=body.result, error=body.error,
                                receipt=body.receipt, receipt_signature=body.receipt_signature)
    except AppError:
        db.commit()  # keep the expiry / audit bookkeeping even though the result is refused
        raise
    return {"job_id": str(job.id), "status": job.status}
