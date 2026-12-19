"""Tool gateway: the single path from an agent's tool request to a side effect.

request()  - records the request, applies policy, then executes / denies / parks it for approval.
resume()   - continues a parked call after a human decision; re-verifies the approval is bound to
             exactly the stored call (payload hash) before anything runs.
"""

from __future__ import annotations

import concurrent.futures
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.core.config import get_settings
from nexus.core.security import payload_hash
from nexus.db.base import utcnow
from nexus.models import Approval, Goal, Task, ToolExecution
from nexus.services import audit
from nexus.tasks.engine import aware
from nexus.tools import policy
from nexus.tools.base import ToolContext, ToolError
from nexus.tools.registry import get_tool

log = logging.getLogger("nexus.tools")

OutcomeKind = Literal["result", "denied", "awaiting_approval", "awaiting_node", "rejected", "expired", "error"]


@dataclass
class ToolOutcome:
    kind: OutcomeKind
    execution_id: str
    content: dict[str, Any]

    def for_agent(self) -> str:
        import json

        return json.dumps({"outcome": self.kind, **self.content}, ensure_ascii=False, default=str)[:30000]


def binding_payload(ex: ToolExecution, *, workspace_id, policy_version: str) -> dict[str, Any]:
    """Everything an approval is bound to. Changing any field invalidates the approval."""
    return {
        "workspace_id": str(workspace_id),
        "task_id": str(ex.task_id),
        "agent": ex.agent_name,
        "tool": ex.tool_name,
        "tool_version": ex.tool_version,
        "args": ex.args,
        "policy_version": policy_version,
    }


def _goal_owner(db: Session, task: Task):
    goal = db.get(Goal, task.goal_id) if task.goal_id else None
    return (goal.owner_id if goal else task.created_by_user_id), goal


def _audit_args(spec, args: dict) -> dict:
    return {k: ("[hashed]" if k in spec.sensitive_fields else v) for k, v in args.items()}


def _run(db: Session, ex: ToolExecution, task: Task, owner_id) -> ToolOutcome:
    spec = get_tool(ex.tool_name)
    assert spec is not None
    ctx = ToolContext(db=db, workspace_id=task.workspace_id, task_id=task.id, agent_name=ex.agent_name or "",
                      owner_user_id=owner_id, idempotency_key=ex.idempotency_key or str(ex.id))
    # Idempotency: an identical, already-succeeded call is never executed twice.
    prior = db.scalar(
        select(ToolExecution).where(
            ToolExecution.idempotency_key == ex.idempotency_key, ToolExecution.status == "succeeded",
            ToolExecution.id != ex.id,
        )
    )
    if prior is not None:
        ex.status, ex.result, ex.finished_at = "succeeded", prior.result, utcnow()
        return ToolOutcome("result", str(ex.id), {"tool": ex.tool_name, "result": prior.result, "deduplicated": True})
    if spec.node_capability:
        return _dispatch_to_node(db, ex, task)
    if spec.integration:
        from nexus.core.secretbox import SecretsUnavailable
        from nexus.integrations import service as integrations

        try:
            ctx.integration = integrations.resolve(db, task.workspace_id, spec.integration)
        except SecretsUnavailable as exc:
            ex.status, ex.error, ex.finished_at = "failed", str(exc), utcnow()
            integrations.mark_failed(db, task.workspace_id, spec.integration, str(exc))
            return ToolOutcome("error", str(ex.id), {"tool": ex.tool_name, "error": ex.error})
    ex.status = "running"
    if spec.risk_tier in ("T2", "T3"):
        # Persist "running" before an external side effect: if the process dies mid-call, the call is
        # reported as "outcome unknown" instead of being silently repeated.
        db.commit()
    else:
        db.flush()
    try:
        args = spec.input_model.model_validate(ex.args)
        if spec.uses_db:
            out = spec.handler(ctx, args)  # DB tools must run on this thread's session
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                out = pool.submit(spec.handler, ctx, args).result(timeout=spec.timeout_seconds)
        ex.status, ex.result = "succeeded", out.model_dump(mode="json")
        outcome = ToolOutcome("result", str(ex.id), {"tool": ex.tool_name, "result": ex.result})
    except concurrent.futures.TimeoutError:
        ex.status, ex.error = "failed", f"Timed out after {spec.timeout_seconds}s"
        outcome = ToolOutcome("error", str(ex.id), {"tool": ex.tool_name, "error": ex.error})
    except ToolError as exc:
        ex.status, ex.error = "failed", str(exc)
        outcome = ToolOutcome("error", str(ex.id), {"tool": ex.tool_name, "error": ex.error})
        if spec.integration and type(exc).__name__ == "IntegrationAuthFailed":
            from nexus.integrations import service as integrations

            integrations.mark_failed(db, task.workspace_id, spec.integration, str(exc))
    except Exception as exc:
        log.exception("tool_crashed", extra={"tool": ex.tool_name})
        ex.status, ex.error = "failed", f"Tool failed: {type(exc).__name__}"
        outcome = ToolOutcome("error", str(ex.id), {"tool": ex.tool_name, "error": ex.error})
    ex.finished_at = utcnow()
    audit.record(
        db, action="tool.execute", outcome="success" if ex.status == "succeeded" else "failure", actor_type="agent",
        actor_id=ex.agent_name, workspace_id=task.workspace_id, resource_type="tool_execution", resource_id=ex.id,
        payload=ex.args, details={"tool": ex.tool_name, "tier": spec.risk_tier, "error": ex.error},
    )
    return outcome


def _dispatch_to_node(db: Session, ex: ToolExecution, task: Task) -> ToolOutcome:
    """Local-node tools: sign a leased job for an eligible device; the task waits for its receipt."""
    from nexus.nodes import service as nodes

    try:
        job = nodes.dispatch(db, ex, task)
    except nodes.NoEligibleNode as exc:
        ex.status, ex.error, ex.finished_at = "failed", str(exc), utcnow()
        return ToolOutcome("error", str(ex.id), {"tool": ex.tool_name, "error": ex.error})
    ex.status = "dispatched"
    return ToolOutcome("awaiting_node", str(ex.id), {"tool": ex.tool_name, "job_id": str(job.id),
                                                     "node_id": str(job.node_id)})


def request(db: Session, task: Task, *, tool_name: str, args: Any, reason: str) -> ToolOutcome:
    owner_id, goal = _goal_owner(db, task)
    decision = policy.evaluate(
        db, workspace_id=task.workspace_id, task_id=task.id, agent_name=task.agent_name or "",
        tool_name=tool_name, args=args, owner_user_id=owner_id,
    )
    spec = get_tool(tool_name)
    stored_args = decision.normalized_args if decision.normalized_args is not None else (args if isinstance(args, dict) else {})
    ex = ToolExecution(
        workspace_id=task.workspace_id, task_id=task.id, agent_name=task.agent_name, tool_name=tool_name[:100],
        tool_version=spec.version if spec else "?", args=stored_args, args_hash="", status="pending",
        policy_decision=decision.as_dict(),
    )
    db.add(ex)
    db.flush()
    # Same task + tool + arguments => same key, so a repeated identical call is de-duplicated.
    ex.idempotency_key = payload_hash({"task": str(task.id), "tool": tool_name, "args": stored_args})
    ex.args_hash = payload_hash(binding_payload(ex, workspace_id=task.workspace_id, policy_version=decision.policy_version))
    audit.record(
        db, action="policy.decision", outcome="denied" if decision.decision == "deny" else "success",
        actor_type="system", actor_id="policy", workspace_id=task.workspace_id, resource_type="tool_execution",
        resource_id=ex.id, payload=stored_args,
        details={"tool": tool_name, "agent": task.agent_name, "reason_given": reason[:500], **decision.as_dict()},
    )
    if decision.decision == "deny":
        ex.status, ex.error, ex.finished_at = "denied", "; ".join(decision.reasons), utcnow()
        return ToolOutcome("denied", str(ex.id), {"tool": tool_name, "reasons": decision.reasons})
    if decision.decision == "allow":
        return _run(db, ex, task, owner_id)

    assert spec is not None
    s = get_settings()
    ttl = s.step_up_approval_ttl_minutes if decision.step_up else s.approval_ttl_minutes
    ap = Approval(
        workspace_id=task.workspace_id, task_id=task.id, tool_execution_id=ex.id, tool_name=tool_name,
        tool_version=spec.version, action_summary=spec.summary(stored_args), reason=reason[:4000],
        consequences=spec.summary(stored_args), payload=binding_payload(ex, workspace_id=task.workspace_id,
                                                                         policy_version=decision.policy_version),
        payload_hash=ex.args_hash, risk_tier=spec.risk_tier, requested_by_agent=task.agent_name or "",
        status="pending", expires_at=utcnow() + timedelta(minutes=ttl), step_up_required=decision.step_up,
        policy_version=decision.policy_version,
    )
    db.add(ap)
    ex.status = "awaiting_approval"
    if goal is not None:
        goal.status_reason = f"Waiting for your approval: {ap.action_summary}"
    db.flush()
    audit.record(
        db, action="approval.requested", outcome="success", actor_type="agent", actor_id=task.agent_name,
        workspace_id=task.workspace_id, resource_type="approval", resource_id=ap.id, payload=ap.payload,
        details={"tool": tool_name, "tier": spec.risk_tier, "step_up": decision.step_up},
    )
    return ToolOutcome("awaiting_approval", str(ex.id), {"tool": tool_name, "approval_id": str(ap.id)})


def resume(db: Session, task: Task, execution_id: str) -> ToolOutcome:
    """Continue a parked tool call. Executes only an approved, unexpired, hash-matching approval."""
    import uuid

    ex = db.get(ToolExecution, uuid.UUID(execution_id))
    if ex is None or ex.task_id != task.id:
        return ToolOutcome("error", execution_id, {"error": "Pending tool call not found"})
    if ex.status == "dispatched":  # a local node still holds the job
        return ToolOutcome("awaiting_node", str(ex.id), {"tool": ex.tool_name})
    ap = db.scalar(select(Approval).where(Approval.tool_execution_id == ex.id))
    if ex.status in ("succeeded", "failed", "denied") and ap is None:
        return ToolOutcome("result" if ex.status == "succeeded" else "error", str(ex.id),
                           {"tool": ex.tool_name, "result": ex.result, "error": ex.error})
    if ap is None:
        return ToolOutcome("error", execution_id, {"error": "Pending tool call not found"})
    if ex.status == "running":
        ex.status, ex.error, ex.finished_at = "failed", "Outcome unknown: the worker stopped mid-call; not retried", utcnow()
        return ToolOutcome("error", str(ex.id), {"tool": ex.tool_name, "error": ex.error})
    if ex.status in ("succeeded", "failed", "denied"):
        return ToolOutcome("result" if ex.status == "succeeded" else "error", str(ex.id),
                           {"tool": ex.tool_name, "result": ex.result, "error": ex.error})
    owner_id, goal = _goal_owner(db, task)
    if goal is not None:
        goal.status_reason = None
    if ap.status == "rejected":
        ex.status, ex.error, ex.finished_at = "denied", "Rejected by a human reviewer", utcnow()
        return ToolOutcome("rejected", str(ex.id), {"tool": ex.tool_name, "note": ap.decision_note or ""})
    if ap.status == "expired" or (ap.status == "pending" and aware(ap.expires_at) <= utcnow()):
        ap.status = "expired"
        ex.status, ex.error, ex.finished_at = "denied", "Approval expired", utcnow()
        return ToolOutcome("expired", str(ex.id), {"tool": ex.tool_name})
    if ap.status == "invalidated":
        ex.status, ex.error, ex.finished_at = "denied", f"Approval invalidated: {ap.decision_note or 'the action changed'}", utcnow()
        return ToolOutcome("denied", str(ex.id), {"tool": ex.tool_name, "reasons": [ex.error]})
    if ap.status != "approved":
        return ToolOutcome("error", str(ex.id), {"error": f"Approval is {ap.status}"})
    current = payload_hash(binding_payload(ex, workspace_id=task.workspace_id, policy_version=ap.policy_version))
    if current != ap.payload_hash or current != ex.args_hash or ap.policy_version != get_settings().policy_version:
        ap.status = "invalidated"
        ex.status, ex.error, ex.finished_at = "denied", "Action changed after approval; approval invalidated", utcnow()
        audit.record(db, action="approval.invalidated", outcome="denied", actor_type="system", actor_id="gateway",
                     workspace_id=task.workspace_id, resource_type="approval", resource_id=ap.id,
                     details={"expected": ap.payload_hash, "actual": current})
        return ToolOutcome("denied", str(ex.id), {"tool": ex.tool_name, "reasons": ["Action changed after approval"]})
    # Defence in depth: re-run the non-approval policy checks (kill switch, permissions, config) now.
    recheck = policy.evaluate(db, workspace_id=task.workspace_id, task_id=task.id, agent_name=ex.agent_name or "",
                              tool_name=ex.tool_name, args=ex.args, owner_user_id=owner_id)
    if recheck.decision == "deny" and not recheck.reasons[0].startswith("Tool-call budget"):
        ex.status, ex.error, ex.finished_at = "denied", "; ".join(recheck.reasons), utcnow()
        return ToolOutcome("denied", str(ex.id), {"tool": ex.tool_name, "reasons": recheck.reasons})
    ap.status = "consumed"  # single use
    return _run(db, ex, task, owner_id)
