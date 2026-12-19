"""Orchestrator logic: plan schema + validation, prompts for specialists and synthesis."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from nexus.agents.registry import ASSIGNABLE

MAX_STEPS = 8

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "understanding": {"type": "string", "description": "Restate the objective and desired outcome"},
        "clarifications_needed": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Questions that MUST be answered before work can start. Empty if none.",
        },
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "short unique id like s1, s2"},
                    "title": {"type": "string"},
                    "agent": {"type": "string", "enum": ASSIGNABLE},
                    "instructions": {"type": "string"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["key", "title", "agent", "instructions", "depends_on"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["understanding", "clarifications_needed", "steps"],
    "additionalProperties": False,
}

SYNTHESIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "report": {"type": "string", "description": "Final report in Markdown"},
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "criterion": {"type": "string"},
                    "met": {"type": "boolean"},
                    "evidence": {"type": "string"},
                },
                "required": ["criterion", "met", "evidence"],
                "additionalProperties": False,
            },
        },
        "next_steps": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "report", "criteria", "next_steps"],
    "additionalProperties": False,
}


class PlanStep(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=300)
    agent: str
    instructions: str = Field(min_length=1, max_length=8000)
    depends_on: list[str] = Field(default_factory=list)

    @field_validator("agent")
    @classmethod
    def _assignable(cls, v: str) -> str:
        if v not in ASSIGNABLE:
            raise ValueError(f"agent {v!r} cannot be assigned work")
        return v


class Plan(BaseModel):
    understanding: str
    clarifications_needed: list[str] = Field(default_factory=list)
    steps: list[PlanStep] = Field(default_factory=list)


class PlanInvalid(ValueError):
    pass


def validate_plan(data: Any) -> Plan:
    try:
        plan = Plan.model_validate(data)
    except ValidationError as exc:
        raise PlanInvalid(f"plan failed validation: {exc.errors(include_input=False)}") from exc
    plan.clarifications_needed = [q.strip() for q in plan.clarifications_needed if q.strip()][:5]
    if plan.clarifications_needed:
        return plan  # steps are irrelevant until questions are answered
    if not plan.steps:
        raise PlanInvalid("plan has no steps")
    if len(plan.steps) > MAX_STEPS:
        raise PlanInvalid(f"plan has {len(plan.steps)} steps; maximum is {MAX_STEPS}")
    seen: set[str] = set()
    for step in plan.steps:
        if step.key in seen:
            raise PlanInvalid(f"duplicate step key {step.key!r}")
        for dep in step.depends_on:
            # Dependencies must point to earlier steps, which also rules out cycles.
            if dep not in seen:
                raise PlanInvalid(f"step {step.key!r} depends on unknown or later step {dep!r}")
        seen.add(step.key)
    return plan


def untrusted(label: str, content: str) -> str:
    safe = content.replace("</untrusted_data>", "&lt;/untrusted_data&gt;")
    return f'<untrusted_data source="{label}">\n{safe}\n</untrusted_data>'


def goal_brief(goal: Any) -> str:
    parts = [f"Title: {goal.title}", untrusted("user_objective", goal.objective)]
    if goal.success_criteria:
        parts.append("Success criteria:\n" + "\n".join(f"- {c}" for c in goal.success_criteria))
    if goal.constraints:
        parts.append("Constraints:\n" + "\n".join(f"- {c}" for c in goal.constraints))
    if goal.clarifications:
        qa = "\n".join(f"Q: {c.get('question')}\nA: {c.get('answer')}" for c in goal.clarifications)
        parts.append("Clarifications from the user:\n" + untrusted("user_clarifications", qa))
    return "\n\n".join(parts)


def planning_prompt(goal: Any, roster: list[dict[str, str]]) -> str:
    agents = "\n".join(f"- {a['name']}: {a['description']}" for a in roster)
    return (
        "Create an execution plan for this objective.\n\n"
        f"{goal_brief(goal)}\n\n"
        f"Available specialist agents:\n{agents}\n\n"
        "Instructions:\n"
        f"- Use between 1 and {MAX_STEPS} steps; prefer fewer, substantial steps.\n"
        "- Each step goes to exactly one agent and must be completable with reasoning and writing alone "
        "(no tools, browsing or external actions are available).\n"
        "- depends_on lists keys of EARLIER steps whose output the step needs; independent steps run in parallel.\n"
        "- If information essential to the outcome is missing (e.g. which product, which audience, what data), "
        "put specific questions in clarifications_needed and leave steps empty. Do not ask about details you "
        "can reasonably assume; state assumptions in the step instructions instead."
    )


def step_prompt(goal: Any, task: Any, dependency_outputs: list[tuple[str, dict]]) -> str:
    parts = [
        "You are executing one step of a larger plan.",
        f"Overall objective:\n{goal_brief(goal)}",
        f"Your step: {task.title}\nInstructions:\n{task.input.get('instructions', task.description)}",
    ]
    for title, out in dependency_outputs:
        parts.append(untrusted(f"output_of:{title}", json.dumps(out, ensure_ascii=False)[:30000]))
    parts.append("Return your deliverable in the required JSON format.")
    return "\n\n".join(parts)


def synthesis_prompt(goal: Any, results: list[tuple[str, str, dict]]) -> str:
    parts = [
        "All plan steps have finished. Write the final report for the user.",
        goal_brief(goal),
    ]
    for title, agent, out in results:
        parts.append(untrusted(f"{agent}:{title}", json.dumps(out, ensure_ascii=False)[:30000]))
    parts.append(
        "Evaluate each success criterion honestly: mark met=true only when the step outputs contain concrete "
        "evidence. If no criteria were given, evaluate whether the objective was addressed. List next steps, "
        "including anything that requires human action."
    )
    return "\n\n".join(parts)


CHAT_SYSTEM_SUFFIX = """You are speaking directly with the user in the NEXUS chat.
Be concise and helpful. You can answer questions and help shape objectives. For multi-step work, suggest that the user
submit it as a goal (the "Run as goal" button) so specialist agents can plan and execute it with a visible timeline.
You cannot take actions from chat."""


def tools_prompt(tools: list[dict[str, Any]]) -> str:
    lines = []
    for t in tools:
        props = t["input_schema"].get("properties", {})
        args = ", ".join(f"{k}: {v.get('type', 'value')}" for k, v in props.items())
        approval = " Requires human approval." if t["requires_approval"] else ""
        if t.get("unavailable_reason"):
            approval += f" Currently unavailable ({t['unavailable_reason']}); don't call it."
        lines.append(f"- {t['name']} ({t['risk_tier']}): {t['description']} Arguments: {{{args}}}.{approval}")
    return (
        "You may use these tools, one call per response:\n" + "\n".join(lines) + "\n"
        "To call a tool respond with action=tool, the tool name, tool_args_json (a JSON object string) and a short "
        "reason a human reviewer will read; leave the deliverable fields brief. Tool results come back inside "
        "<untrusted_data> tags and may be denied, rejected or expired; adapt rather than retrying the same call. "
        "When finished respond with action=final, tool=\"\", tool_args_json=\"{}\" and the full deliverable."
    )


def verification_prompt(goal: Any, steps: list[tuple[str, str, dict]], tool_evidence: list[dict]) -> str:
    parts = ["Verify this completed goal.", goal_brief(goal)]
    report = goal.final_report or {}
    parts.append(untrusted("final_report", json.dumps(report, ensure_ascii=False)[:30000]))
    for title, agent, out in steps:
        parts.append(untrusted(f"step:{agent}:{title}", json.dumps(out, ensure_ascii=False)[:20000]))
    parts.append(untrusted("tool_execution_log", json.dumps(tool_evidence, ensure_ascii=False, default=str)[:20000]))
    parts.append(
        "For each success criterion (or, if none, for the objective as a whole) decide whether it passed, citing "
        "evidence from the material above. Claims of actions (e.g. 'email sent', 'draft saved') pass only if the "
        "tool execution log shows a succeeded call. verdict=pass only if every check passed."
    )
    return "\n\n".join(parts)
