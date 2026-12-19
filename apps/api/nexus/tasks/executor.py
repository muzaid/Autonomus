"""Runs one leased task through its agent and records the outcome.

Task kinds:
  plan        - orchestrator returns a validated plan
  execute     - a specialist works on one step; tool-enabled agents loop: tool call -> policy gate ->
                result -> next call ... -> final deliverable. A call that needs approval parks the
                task in `awaiting_approval` with its transcript saved in `task.state`; after the human
                decision the task is re-queued and resumes exactly where it stopped.
  synthesize  - orchestrator writes the final report
  verify      - auditor checks the report against step outputs and recorded tool evidence
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.agents import orchestrator as orch
from nexus.agents.registry import AGENTS, ASSIGNABLE, get_spec, step_schema
from nexus.ai.providers import LLMError, LLMMessage, LLMOutputInvalid, LLMRequest, ProviderNotConfigured, get_provider
from nexus.core.config import get_settings
from nexus.db.base import utcnow
from nexus.models import Agent, AgentExecution, Goal, Task, TaskDependency, ToolExecution
from nexus.services import audit, goals
from nexus.tasks import engine
from nexus.tools import gateway
from nexus.tools.registry import TOOLS

log = logging.getLogger("nexus.executor")


class TaskInputError(RuntimeError):
    pass


class Paused(Exception):
    """Raised internally when a task parks for human approval."""


def _agent_row(db: Session, task: Task) -> Agent | None:
    return db.get(Agent, task.assigned_agent_id) if task.assigned_agent_id else None


def _tool_evidence(db: Session, goal: Goal) -> list[dict[str, Any]]:
    task_ids = [t.id for t in goals.goal_tasks(db, goal.id)]
    rows = db.scalars(select(ToolExecution).where(ToolExecution.task_id.in_(task_ids)).order_by(ToolExecution.started_at))
    return [{"tool": r.tool_name, "agent": r.agent_name, "status": r.status, "args": r.args,
             "result": r.result, "error": r.error} for r in rows]


def _roster() -> list[dict[str, str]]:
    out = []
    for n in ASSIGNABLE:
        tools = AGENTS[n].allowed_tools
        desc = AGENTS[n].description
        if tools:
            desc += " Tools: " + ", ".join(f"{t} ({TOOLS[t].risk_tier}{', needs approval' if TOOLS[t].requires_approval else ''})" for t in tools)
        out.append({"name": n, "description": desc})
    return out


def _describe_tool(db: Session, task: Task, name: str) -> dict[str, Any]:
    d = TOOLS[name].describe()
    if TOOLS[name].integration:
        from nexus.integrations.service import tool_problem

        d["unavailable_reason"] = tool_problem(db, task.workspace_id, TOOLS[name], None)
    return d


def _prompt(db: Session, task: Task, goal: Goal) -> tuple[str, dict[str, Any]]:
    spec = get_spec(task.agent_name or "orchestrator")
    if task.kind == "plan":
        return orch.planning_prompt(goal, _roster()), orch.PLAN_SCHEMA
    if task.kind == "synthesize":
        steps = [t for t in goals.goal_tasks(db, goal.id) if t.kind == "execute" and t.status in engine.DONE]
        return orch.synthesis_prompt(goal, [(t.title, t.agent_name or "", t.output or {}) for t in steps]), orch.SYNTHESIS_SCHEMA
    if task.kind == "verify":
        steps = [t for t in goals.goal_tasks(db, goal.id) if t.kind == "execute"]
        return orch.verification_prompt(goal, [(t.title, t.agent_name or "", t.output or {}) for t in steps],
                                        _tool_evidence(db, goal)), spec.output_schema
    dep_ids = db.scalars(select(TaskDependency.depends_on_task_id).where(TaskDependency.task_id == task.id))
    deps = [db.get(Task, i) for i in dep_ids]
    prompt = orch.step_prompt(goal, task, [(d.title, d.output or {}) for d in deps if d])
    if spec.allowed_tools:
        prompt += "\n\n" + orch.tools_prompt([_describe_tool(db, task, t) for t in spec.allowed_tools])
        return prompt, step_schema(spec.allowed_tools)
    return prompt, spec.output_schema


def _request(task: Task, agent: Agent | None, messages: list[dict], schema: dict) -> tuple[LLMRequest, str | None]:
    spec = get_spec(task.agent_name or "orchestrator")
    cfg = {**spec.default_model_config(), **((agent.model_config_ if agent else None) or {})}
    limits = {**spec.default_limits(), **((agent.limits if agent else None) or {})}
    return LLMRequest(
        system=spec.system_prompt(),
        messages=[LLMMessage(role=m["role"], content=m["content"]) for m in messages],
        max_tokens=int(cfg.get("max_tokens") or spec.max_tokens),
        json_schema=schema,
        effort=cfg.get("effort"),
        model=cfg.get("model"),
        timeout_seconds=float(limits.get("timeout_seconds") or spec.timeout_seconds),
    ), cfg.get("provider")


class _Usage:
    def __init__(self) -> None:
        self.model: str | None = None
        self.input_tokens = 0
        self.output_tokens = 0

    def add(self, r) -> None:
        self.model = f"{r.provider}:{r.model}"
        self.input_tokens += r.input_tokens
        self.output_tokens += r.output_tokens


def _call(db: Session, task: Task, agent: Agent | None, messages: list[dict], schema: dict, usage: _Usage):
    req, provider = _request(task, agent, messages, schema)
    db.commit()  # never hold a DB transaction open across a slow LLM call
    result = get_provider(provider).generate(req)
    usage.add(result)
    if not isinstance(result.data, dict):
        raise LLMOutputInvalid("Model did not return a JSON object")
    return result


def _save_state(db: Session, task: Task, state: dict) -> None:
    task.state = json.loads(json.dumps(state))  # new object so the JSON column is marked dirty


def _park(db: Session, task: Task, state: dict, messages: list[dict], outcome, worker_id: str) -> None:
    """Save the transcript and park the task until a human decides or a local node reports back.

    The job (if any) and the parked state are committed together at the end of run_task, so a node
    can never deliver a result before the task is waiting for it.
    """
    _save_state(db, task, {**state, "messages": messages, "pending_execution_id": outcome.execution_id})
    if not engine.holds_lease(db, task, worker_id):
        raise Paused()
    payload = {"tool": outcome.content.get("tool")}
    if outcome.kind == "awaiting_approval":
        payload["approval_id"] = outcome.content["approval_id"]
    else:
        payload.update(job_id=outcome.content.get("job_id"), node_id=outcome.content.get("node_id"))
    engine.transition(db, task, outcome.kind, actor_type="agent", actor_id=task.agent_name, payload=payload)
    raise Paused()


def _run_tool_loop(db: Session, task: Task, agent: Agent | None, prompt: str, schema: dict, usage: _Usage,
                   worker_id: str) -> dict[str, Any]:
    state = dict(task.state or {})
    messages: list[dict] = state.get("messages") or [{"role": "user", "content": prompt}]
    pending = state.get("pending_execution_id")
    if pending:
        outcome = gateway.resume(db, task, pending)
        if outcome.kind in ("awaiting_approval", "awaiting_node"):  # approved call now runs on a local node
            _park(db, task, state, messages, outcome, worker_id)
        messages.append({"role": "user", "content": orch.untrusted(f"tool_result:{outcome.content.get('tool')}", outcome.for_agent())})
        state["pending_execution_id"] = None
    max_rounds = get_settings().max_tool_calls_per_task + 2
    for round_no in range(max_rounds):
        _save_state(db, task, {**state, "messages": messages})
        force_final = round_no == max_rounds - 1
        if force_final:
            messages.append({"role": "user", "content": "Tool budget reached. Respond now with action=final and your deliverable."})
        result = _call(db, task, agent, messages, schema, usage)
        data = result.data
        if data.get("action") != "tool" or not data.get("tool") or force_final:
            return data.get("deliverable") or {}
        messages.append({"role": "assistant", "content": result.text})
        try:
            args = json.loads(data.get("tool_args_json") or "{}")
        except json.JSONDecodeError:
            args = None
        outcome = gateway.request(db, task, tool_name=data["tool"], args=args, reason=data.get("reason", ""))
        if outcome.kind in ("awaiting_approval", "awaiting_node"):
            _park(db, task, state, messages, outcome, worker_id)
        messages.append({"role": "user", "content": orch.untrusted(f"tool_result:{data['tool']}", outcome.for_agent())})
    raise LLMOutputInvalid("Agent did not finish within the round limit")


def run_task(db: Session, task: Task, *, worker_id: str) -> None:
    """Execute a task the caller has leased. Never raises for agent/LLM failures."""
    agent = _agent_row(db, task)
    goal = db.get(Goal, task.goal_id) if task.goal_id else None
    execution = AgentExecution(agent_id=agent.id, task_id=task.id, status="running", input={"kind": task.kind}) if agent else None
    if execution:
        db.add(execution)
    if agent:
        if not agent.enabled:
            engine.fail(db, task, f"Agent {agent.name} is disabled", retryable=False, worker_id=worker_id)
            goals.on_task_finished(db, task)
            db.commit()
            return
        agent.status, agent.last_heartbeat_at = "busy", utcnow()
    db.commit()

    usage = _Usage()
    outcome: str
    output: dict[str, Any] = {}
    try:
        if goal is None:
            raise TaskInputError("Task has no goal")
        prompt, schema = _prompt(db, task, goal)
        spec = get_spec(task.agent_name or "orchestrator")
        if task.kind == "execute" and spec.allowed_tools:
            output = _run_tool_loop(db, task, agent, prompt, schema, usage, worker_id)
            engine.complete(db, task, output, worker_id=worker_id)
        else:
            result = _call(db, task, agent, [{"role": "user", "content": prompt}], schema, usage)
            if task.kind == "plan":
                plan = orch.validate_plan(result.data)
                output = plan.model_dump()
                if engine.complete(db, task, output, worker_id=worker_id):
                    goals.apply_plan(db, goal, plan, plan_task=task)
            else:
                output = result.data
                engine.complete(db, task, output, worker_id=worker_id)
        outcome = "succeeded"
    except Paused:
        outcome, output = "waiting", {}
    except ProviderNotConfigured as exc:
        engine.fail(db, task, str(exc), retryable=False, worker_id=worker_id)
        outcome, output = "failed", {"error": str(exc)}
    except (LLMError, orch.PlanInvalid) as exc:
        retryable = getattr(exc, "retryable", False) or isinstance(exc, orch.PlanInvalid)
        engine.fail(db, task, str(exc), retryable=retryable, worker_id=worker_id)
        outcome, output = "failed", {"error": str(exc)}
    except Exception as exc:  # unexpected bug: record it, never leave the task leased forever
        log.exception("task_execution_error", extra={"task_id": str(task.id)})
        db.rollback()
        engine.fail(db, task, f"Internal error: {type(exc).__name__}", retryable=True, worker_id=worker_id)
        outcome, output = "failed", {"error": type(exc).__name__}

    db.flush()
    if task.status in {"completed", "failed"}:
        goals.on_task_finished(db, task)
    if execution:
        execution.status = outcome
        execution.model = usage.model
        execution.input_tokens, execution.output_tokens = usage.input_tokens, usage.output_tokens
        execution.output = output if outcome == "succeeded" else None
        execution.error = str(output.get("error"))[:4000] if outcome == "failed" else None
        execution.finished_at = utcnow()
    if agent:
        still_busy = db.scalar(
            select(Task.id).where(Task.assigned_agent_id == agent.id, Task.status == "running", Task.id != task.id).limit(1)
        )
        agent.status = "busy" if still_busy else ("error" if outcome == "failed" and task.status == "failed" else "idle")
        agent.last_heartbeat_at = utcnow()
    audit.record(
        db, action=f"task.{task.kind}", outcome="failure" if outcome == "failed" else "success",
        actor_type="agent", actor_id=task.agent_name, workspace_id=task.workspace_id, resource_type="task",
        resource_id=task.id, details={"status": task.status, "attempt": task.attempts},
    )
    db.commit()
