"""Local node lifecycle and the leased-job protocol.

Pairing:  an admin creates a node (one-time code, 15 min) -> the device registers with the code and
          its public key (proof of possession) -> status `pending` -> the admin compares the
          fingerprint, grants capabilities and folders, re-enters their password -> `active`.
Jobs:     the gateway dispatches an authorised tool call as a signed envelope for one node. The node
          claims it (atomic lease), verifies it, runs it inside the granted folder and returns a
          signed receipt. Results are accepted only from the leasing node, before the lease expires.
Control:  pause / quarantine / revoke, the workspace kill switch, task cancellation and lease expiry
          all cancel outstanding jobs, and the waiting task is told why.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.orm import Session

from nexus.core import node_crypto
from nexus.core.config import get_settings
from nexus.core.errors import AppError, NotFound, Unauthorized
from nexus.core.security import canonical_json, payload_hash, verify_password
from nexus.db.base import utcnow
from nexus.models import JobLease, LocalNode, NodeRequestNonce, Task, ToolExecution, User, Workspace
from nexus.services import audit
from nexus.tasks import engine
from nexus.tools.base import ToolSpec
from nexus.tools.local_tools import CAPABILITIES
from nexus.tools.registry import get_tool

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
OPEN_JOB = ("queued", "leased")
NODE_STATUSES = ("pairing", "pending", "active", "paused", "quarantined", "revoked")


class NodeStateError(AppError):
    status_code, code = 409, "node_state"


class NoEligibleNode(RuntimeError):
    pass


def _norm_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def _code_hash(code: str) -> str:
    return hashlib.sha256(("nexus-node-pairing:" + _norm_code(code)).encode()).hexdigest()


def get_node(db: Session, workspace_id: uuid.UUID, node_id: uuid.UUID) -> LocalNode:
    node = db.scalar(select(LocalNode).where(LocalNode.id == node_id, LocalNode.workspace_id == workspace_id))
    if node is None:
        raise NotFound("Local node not found")
    return node


def is_online(node: LocalNode) -> bool:
    seen = engine.aware(node.last_seen_at)
    return bool(seen and (utcnow() - seen).total_seconds() <= get_settings().node_offline_after_seconds)


# ---------------------------------------------------------------- pairing and administration

def create_pairing(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, name: str) -> tuple[LocalNode, str]:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
    node = LocalNode(workspace_id=workspace_id, name=name, status="pairing", created_by=user_id,
                     enrollment_code_hash=_code_hash(code),
                     enrollment_expires_at=utcnow() + timedelta(minutes=get_settings().node_pairing_ttl_minutes),
                     capabilities=[], allowed_paths=[], reported_capabilities=[], reported_paths=[])
    db.add(node)
    db.flush()
    audit.record(db, action="node.pairing_created", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=workspace_id, resource_type="local_node", resource_id=node.id, details={"name": name})
    return node, code


def register(db: Session, *, code: str, public_key: str, proof: str, platform: str | None, agent_version: str | None,
             capabilities: list[str], roots: list[dict[str, Any]], ip: str | None) -> LocalNode:
    node = db.scalar(select(LocalNode).where(LocalNode.enrollment_code_hash == _code_hash(code)))
    if node is None or node.status != "pairing" or engine.aware(node.enrollment_expires_at) <= utcnow():
        audit.record_independent(action="node.register", outcome="denied", actor_type="anonymous", ip=ip,
                                 details={"reason": "invalid or expired pairing code"})
        raise Unauthorized("This pairing code is invalid, already used or expired", code="pairing_invalid")
    try:
        node_crypto.load_public_key(public_key)
    except Exception as exc:
        raise AppError("Invalid device public key", code="invalid_public_key", status_code=422) from exc
    proof_msg = canonical_json({"purpose": "nexus-node-register", "code": _norm_code(code), "public_key": public_key})
    if not node_crypto.verify(public_key, proof_msg.encode(), proof):
        raise Unauthorized("The device could not prove it holds the private key", code="proof_invalid")
    if db.scalar(select(LocalNode.id).where(LocalNode.device_public_key == public_key)):
        raise AppError("This device key is already registered", code="key_in_use", status_code=409)
    node.device_public_key = public_key
    node.fingerprint = node_crypto.fingerprint(public_key)
    node.reported_capabilities = sorted({c for c in capabilities if c in CAPABILITIES})
    node.reported_paths = roots
    node.platform, node.agent_version = platform, agent_version
    node.enrollment_code_hash, node.enrollment_expires_at = None, None  # single use
    node.status, node.registered_at, node.last_seen_at = "pending", utcnow(), utcnow()
    audit.record(db, action="node.registered", outcome="success", actor_type="node", actor_id=str(node.id),
                 workspace_id=node.workspace_id, resource_type="local_node", resource_id=node.id, ip=ip,
                 details={"fingerprint": node.fingerprint, "capabilities": node.reported_capabilities,
                          "roots": [r["name"] for r in roots], "platform": platform})
    return node


def _check_password(db: Session, user_id: uuid.UUID, password: str | None, *, workspace_id, node_id, ip) -> None:
    user = db.get(User, user_id)
    if not password or not user or not user.password_hash or not verify_password(password, user.password_hash):
        audit.record_independent(action="node.step_up", outcome="failure", actor_type="user", actor_id=user_id,
                                 workspace_id=workspace_id, resource_type="local_node", resource_id=node_id, ip=ip)
        raise Unauthorized("Re-enter your password to change what this device can access", code="reauth_failed")


def _grant(node: LocalNode, capabilities: list[str], roots: list[dict[str, Any]]) -> tuple[list[str], list[dict]]:
    """Grants can only narrow what the device itself offered."""
    offered_caps = set(node.reported_capabilities or [])
    bad = [c for c in capabilities if c not in offered_caps]
    if bad:
        raise AppError(f"The device does not offer: {', '.join(bad)}", code="capability_not_offered", status_code=422)
    offered = {r["name"]: r for r in node.reported_paths or []}
    granted = []
    for r in roots:
        o = offered.get(r["name"])
        if o is None:
            raise AppError(f"The device does not offer the folder '{r['name']}'", code="root_not_offered", status_code=422)
        if r.get("writable") and not o.get("writable"):
            raise AppError(f"The device offers '{r['name']}' read-only", code="root_read_only", status_code=422)
        granted.append({"name": o["name"], "path": o["path"], "writable": bool(r.get("writable"))})
    return sorted(set(capabilities)), sorted(granted, key=lambda r: r["name"])


def approve(db: Session, node: LocalNode, *, user_id: uuid.UUID, fingerprint: str, capabilities: list[str],
            roots: list[dict[str, Any]], password: str | None, ip: str | None) -> LocalNode:
    if node.status != "pending":
        raise NodeStateError(f"Only a node waiting for confirmation can be approved (this one is {node.status})")
    if not secrets.compare_digest(fingerprint.strip().upper(), node.fingerprint or ""):
        raise AppError("The fingerprint does not match the device; do not approve it", code="fingerprint_mismatch",
                       status_code=409)
    _check_password(db, user_id, password, workspace_id=node.workspace_id, node_id=node.id, ip=ip)
    node.capabilities, node.allowed_paths = _grant(node, capabilities, roots)
    node.status, node.status_reason = "active", None
    node.approved_by, node.approved_at = user_id, utcnow()
    audit.record(db, action="node.approved", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=node.workspace_id, resource_type="local_node", resource_id=node.id, ip=ip,
                 details={"capabilities": node.capabilities, "roots": node.allowed_paths, "fingerprint": node.fingerprint})
    return node


def update_scope(db: Session, node: LocalNode, *, user_id: uuid.UUID, capabilities: list[str],
                 roots: list[dict[str, Any]], password: str | None, ip: str | None) -> LocalNode:
    if node.status in ("pairing", "pending", "revoked"):
        raise NodeStateError(f"This node is {node.status}; its access cannot be changed")
    caps, granted = _grant(node, capabilities, roots)
    old_roots = {(r["name"], bool(r.get("writable"))) for r in node.allowed_paths or []}
    widened = not set(caps) <= set(node.capabilities or []) or any(
        (r["name"], r["writable"]) not in old_roots and not (not r["writable"] and (r["name"], True) in old_roots)
        for r in granted
    )
    if widened:
        _check_password(db, user_id, password, workspace_id=node.workspace_id, node_id=node.id, ip=ip)
    removed_caps = set(node.capabilities or []) - set(caps)
    node.capabilities, node.allowed_paths = caps, granted
    # Queued work that the new scope no longer allows is cancelled rather than left to fail on the device.
    for job in db.scalars(select(JobLease).where(JobLease.node_id == node.id, JobLease.status == "queued")):
        root = (job.payload.get("grant", {}).get("roots") or [{}])[0].get("name")
        if job.capability in removed_caps or (root and root not in {r["name"] for r in granted}):
            finish_job(db, job, "cancelled", error="The node's access was narrowed before the job started")
    audit.record(db, action="node.scope_changed", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=node.workspace_id, resource_type="local_node", resource_id=node.id, ip=ip,
                 details={"capabilities": caps, "roots": granted, "widened": widened})
    return node


def set_status(db: Session, node: LocalNode, action: str, *, user_id: uuid.UUID, reason: str | None,
               password: str | None = None, ip: str | None = None) -> LocalNode:
    """pause | resume | quarantine | revoke."""
    allowed = {
        "pause": ({"active"}, "paused"),
        "resume": ({"paused", "quarantined"}, "active"),
        "quarantine": ({"active", "paused", "pending"}, "quarantined"),
        "revoke": ({"pairing", "pending", "active", "paused", "quarantined"}, "revoked"),
    }
    sources, target = allowed[action]
    if node.status not in sources:
        raise NodeStateError(f"Cannot {action} a node that is {node.status}")
    if action == "resume" and node.status == "quarantined":
        # Releasing a quarantined device is a trust decision: re-authenticate.
        _check_password(db, user_id, password, workspace_id=node.workspace_id, node_id=node.id, ip=ip)
    node.status, node.status_reason = target, (reason or None) if target != "active" else None
    why = {"pause": "The node was paused", "quarantine": "The node was quarantined",
           "revoke": "The node was revoked"}.get(action)
    if action == "pause":
        cancel_jobs(db, [JobLease.node_id == node.id, JobLease.status == "queued"], why)
    elif action in ("quarantine", "revoke"):
        cancel_jobs(db, [JobLease.node_id == node.id], why)
    if action == "revoke":
        node.revoked_at = utcnow()
        node.enrollment_code_hash = None
    audit.record(db, action=f"node.{action}", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=node.workspace_id, resource_type="local_node", resource_id=node.id, ip=ip,
                 details={"reason": reason, "status": node.status})
    return node


# ---------------------------------------------------------------- dispatch (server side of a tool call)

def _root_name(args: dict[str, Any]) -> str | None:
    return args.get("root") if isinstance(args, dict) else None


def eligible_nodes(db: Session, workspace_id: uuid.UUID, spec: ToolSpec, args: dict[str, Any]) -> list[LocalNode]:
    q = select(LocalNode).where(LocalNode.workspace_id == workspace_id, LocalNode.status == "active")
    if args.get("node_id"):
        q = q.where(LocalNode.id == uuid.UUID(str(args["node_id"])))
    out = []
    root = _root_name(args)
    for n in db.scalars(q):
        if spec.node_capability not in (n.capabilities or []):
            continue
        if spec.node_root_access:
            r = next((r for r in n.allowed_paths or [] if r["name"] == root), None)
            if r is None or (spec.node_root_access == "write" and not r.get("writable")):
                continue
        out.append(n)
    # Prefer a device that is online now, then the most recently seen.
    return sorted(out, key=lambda n: (not is_online(n), -(engine.aware(n.last_seen_at) or utcnow()).timestamp()))


def eligibility_problem(db: Session, workspace_id: uuid.UUID, spec: ToolSpec, args: dict[str, Any]) -> str | None:
    if eligible_nodes(db, workspace_id, spec, args):
        return None
    root = _root_name(args)
    where = f" with {'write' if spec.node_root_access == 'write' else 'read'} access to the folder '{root}'" if root else ""
    return f"No active local node is granted {spec.node_capability}{where}"


def dispatch(db: Session, ex: ToolExecution, task: Task) -> JobLease:
    spec = get_tool(ex.tool_name)
    assert spec is not None and spec.node_capability
    nodes = eligible_nodes(db, task.workspace_id, spec, ex.args)
    if not nodes:
        raise NoEligibleNode(eligibility_problem(db, task.workspace_id, spec, ex.args) or "No eligible node")
    node = nodes[0]
    s = get_settings()
    root = _root_name(ex.args)
    roots = [r for r in node.allowed_paths if r["name"] == root] if spec.node_root_access else []
    job_id, now = uuid.uuid4(), utcnow()
    envelope = {
        "v": 1,
        "job_id": str(job_id),
        "node_id": str(node.id),
        "workspace_id": str(task.workspace_id),
        "task_id": str(task.id),
        "tool_execution_id": str(ex.id),
        "tool": spec.name,
        "capability": spec.node_capability,
        "args": {k: v for k, v in ex.args.items() if k != "node_id"},
        "grant": {"capabilities": [spec.node_capability], "roots": roots},
        "limits": {"timeout_seconds": spec.timeout_seconds, "max_output_bytes": 1_000_000},
        "nonce": secrets.token_urlsafe(24),
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=s.node_job_claim_ttl_seconds)).isoformat(),
    }
    job = JobLease(id=job_id, workspace_id=task.workspace_id, node_id=node.id, task_id=task.id, tool_execution_id=ex.id,
                   capability=spec.node_capability, payload=envelope, signed_payload_hash=payload_hash(envelope),
                   signature=node_crypto.sign_server(envelope), nonce=envelope["nonce"], status="queued",
                   created_at=now, expires_at=now + timedelta(seconds=s.node_job_claim_ttl_seconds))
    db.add(job)
    db.flush()
    audit.record(db, action="node.job_dispatched", outcome="success", actor_type="system", actor_id="gateway",
                 workspace_id=task.workspace_id, resource_type="job_lease", resource_id=job.id,
                 payload=envelope, details={"node_id": str(node.id), "tool": spec.name})
    return job


# ---------------------------------------------------------------- results, cancellation and expiry

def _requeue_waiting_task(db: Session, job: JobLease, why: str) -> None:
    task = db.get(Task, job.task_id) if job.task_id else None
    if task is not None and task.status == "awaiting_node":
        task.attempts = max(0, task.attempts - 1)  # waiting on a device is not a failed attempt
        engine.transition(db, task, "queued", actor_type="system", actor_id="node_gateway",
                          payload={"job_id": str(job.id), "job_status": job.status, "why": why})


def finish_job(db: Session, job: JobLease, status: str, *, result: dict | None = None, error: str | None = None,
               receipt_signature: str | None = None, requeue: bool = True) -> None:
    job.status, job.result, job.error, job.finished_at = status, result, error, utcnow()
    job.receipt_signature = receipt_signature
    ex = db.get(ToolExecution, job.tool_execution_id) if job.tool_execution_id else None
    if ex is not None and ex.status == "dispatched":
        if status == "succeeded":
            ex.status, ex.result = "succeeded", result
        else:
            ex.status, ex.error = "failed", error or f"Local job {status}"
        ex.finished_at = utcnow()
        audit.record(db, action="tool.execute", outcome="success" if status == "succeeded" else "failure",
                     actor_type="node", actor_id=str(job.node_id), workspace_id=job.workspace_id,
                     resource_type="tool_execution", resource_id=ex.id, payload=ex.args,
                     details={"tool": ex.tool_name, "job_id": str(job.id), "job_status": status, "error": ex.error})
    if requeue:
        _requeue_waiting_task(db, job, status)


def cancel_jobs(db: Session, where: list, reason: str, *, requeue: bool = True) -> int:
    n = 0
    for job in db.scalars(select(JobLease).where(JobLease.status.in_(OPEN_JOB), *where)):
        finish_job(db, job, "cancelled", error=reason, requeue=requeue)
        n += 1
    return n


def cancel_workspace_jobs(db: Session, workspace_id: uuid.UUID, reason: str) -> int:
    return cancel_jobs(db, [JobLease.workspace_id == workspace_id], reason)


def cancel_task_jobs(db: Session, task_id: uuid.UUID) -> int:
    return cancel_jobs(db, [JobLease.task_id == task_id], "The task was cancelled", requeue=False)


def expire_jobs(db: Session) -> int:
    now = utcnow()
    n = 0
    stale = select(JobLease).where(or_(
        and_(JobLease.status == "queued", JobLease.expires_at <= now),
        and_(JobLease.status == "leased", JobLease.lease_expires_at <= now),
    ))
    for job in db.scalars(stale):
        msg = ("No local node picked up the job in time (is the device online?)" if job.status == "queued"
               else "The local node did not return a result before its lease ran out")
        finish_job(db, job, "expired", error=msg)
        audit.record(db, action="node.job_expired", outcome="failure", actor_type="system", actor_id="node_gateway",
                     workspace_id=job.workspace_id, resource_type="job_lease", resource_id=job.id, details={"why": msg})
        n += 1
    # Request nonces only need to outlive the accepted clock skew.
    db.execute(delete(NodeRequestNonce).where(
        NodeRequestNonce.created_at <= now - timedelta(seconds=node_crypto.REQUEST_MAX_SKEW_SECONDS * 2)))
    return n


# ---------------------------------------------------------------- device-facing operations

def heartbeat(db: Session, node: LocalNode, *, agent_version: str | None, capabilities: list[str] | None,
              roots: list[dict[str, Any]] | None) -> dict[str, Any]:
    node.last_seen_at = utcnow()
    if agent_version:
        node.agent_version = agent_version
    if capabilities is not None:
        node.reported_capabilities = sorted({c for c in capabilities if c in CAPABILITIES})
    if roots is not None:
        node.reported_paths = roots
    return device_view(node)


def device_view(node: LocalNode) -> dict[str, Any]:
    return {"node_id": str(node.id), "status": node.status, "status_reason": node.status_reason,
            "granted": {"capabilities": node.capabilities or [], "roots": node.allowed_paths or []},
            "server_time": utcnow().isoformat()}


def claim(db: Session, node: LocalNode) -> JobLease | None:
    if node.status != "active":
        return None
    ws = db.get(Workspace, node.workspace_id)
    if ws is None or ws.paused_at is not None:
        return None
    expire_jobs(db)
    now = utcnow()
    candidate = db.scalar(select(JobLease).where(JobLease.node_id == node.id, JobLease.status == "queued",
                                                 JobLease.expires_at > now).order_by(JobLease.created_at).limit(1))
    if candidate is None:
        return None
    lease_until = now + timedelta(seconds=int(candidate.payload["limits"]["timeout_seconds"])
                                  + get_settings().node_lease_grace_seconds)
    won = db.execute(update(JobLease).where(JobLease.id == candidate.id, JobLease.status == "queued")
                     .values(status="leased", leased_at=now, lease_expires_at=lease_until)).rowcount
    if not won:
        return None
    db.refresh(candidate)
    audit.record(db, action="node.job_leased", outcome="success", actor_type="node", actor_id=str(node.id),
                 workspace_id=node.workspace_id, resource_type="job_lease", resource_id=candidate.id)
    return candidate


class ResultRejected(AppError):
    status_code, code = 409, "result_rejected"


def submit_result(db: Session, node: LocalNode, job_id: uuid.UUID, *, status: str, result: dict | None,
                  error: str | None, receipt: dict[str, Any], receipt_signature: str) -> JobLease:
    job = db.get(JobLease, job_id)
    if job is None or job.node_id != node.id:
        raise NotFound("Job not found")
    if job.status != "leased":
        raise ResultRejected(f"This job is {job.status}; the result was discarded")
    if engine.aware(job.lease_expires_at) <= utcnow():
        finish_job(db, job, "expired", error="The result arrived after the lease expired")
        raise ResultRejected("The lease expired before the result arrived; the result was discarded")
    expected = {"job_id": str(job.id), "nonce": job.nonce, "payload_hash": job.signed_payload_hash, "status": status,
                "result_hash": payload_hash(result if status == "succeeded" else {"error": error})}
    if any(receipt.get(k) != v for k, v in expected.items()) or not node_crypto.verify(
            node.device_public_key or "", node_crypto.receipt_message(receipt), receipt_signature):
        # The route commits before re-raising, so this denial is kept (same transaction as the nonce).
        audit.record(db, action="node.receipt_invalid", outcome="denied", actor_type="node", actor_id=str(node.id),
                     workspace_id=node.workspace_id, resource_type="job_lease", resource_id=job.id)
        raise ResultRejected("The completion receipt is not valid for this job")
    if status == "succeeded":
        spec = get_tool(job.payload.get("tool", ""))
        try:
            result = spec.output_model.model_validate(result).model_dump(mode="json") if spec else None
        except ValidationError:
            finish_job(db, job, "failed", error="The node returned a malformed result", receipt_signature=receipt_signature)
            return job
        finish_job(db, job, "succeeded", result=result, receipt_signature=receipt_signature)
    else:
        finish_job(db, job, "failed", error=(error or "The node reported a failure")[:2000],
                   receipt_signature=receipt_signature)
    return job
