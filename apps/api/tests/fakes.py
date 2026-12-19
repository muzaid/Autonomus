"""Test doubles for the LLM layer. Never used by application code."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

from nexus.agents.orchestrator import PLAN_SCHEMA, SYNTHESIS_SCHEMA
from nexus.agents.registry import AUDIT_SCHEMA
from nexus.ai.providers import LLMRequest, LLMResult, StreamChunk

Handler = Callable[[LLMRequest], LLMResult]


def result(data=None, text: str = "") -> LLMResult:
    import json

    return LLMResult(text=text or (json.dumps(data) if data is not None else ""), model="fake-1", provider="fake",
                     input_tokens=10, output_tokens=20, stop_reason="end_turn", data=data)


def specialist_output(summary: str) -> dict:
    return {"summary": summary, "result": f"## {summary}\nDetails.", "findings": ["f1"], "open_questions": [],
            "confidence": "medium"}


DEFAULT_PLAN = {
    "understanding": "Launch plan for a coffee shop",
    "clarifications_needed": [],
    "steps": [
        {"key": "s1", "title": "Market research", "agent": "research", "instructions": "Research the market", "depends_on": []},
        {"key": "s2", "title": "Ops schedule", "agent": "operations", "instructions": "Draft a schedule", "depends_on": []},
        {"key": "s3", "title": "Business plan", "agent": "business", "instructions": "Write the plan", "depends_on": ["s1", "s2"]},
    ],
}

SYNTHESIS = {"summary": "Done", "report": "# Report", "criteria": [{"criterion": "Plan exists", "met": True, "evidence": "s3"}],
             "next_steps": ["Review"]}


def kind_of(req: LLMRequest) -> str:
    if req.json_schema is PLAN_SCHEMA:
        return "plan"
    if req.json_schema is SYNTHESIS_SCHEMA:
        return "synthesize"
    if req.json_schema is AUDIT_SCHEMA:
        return "verify"
    if req.json_schema is None:
        return "chat"
    return "execute"


def is_step_schema(req: LLMRequest) -> bool:
    return "action" in (req.json_schema or {}).get("properties", {})


def final(deliverable: dict) -> LLMResult:
    return result({"action": "final", "tool": "", "tool_args_json": "{}", "reason": "", "deliverable": deliverable})


def tool_call(tool: str, args: dict, reason: str = "needed") -> LLMResult:
    import json

    return result({"action": "tool", "tool": tool, "tool_args_json": json.dumps(args), "reason": reason,
                   "deliverable": specialist_output("pending")})


AUDIT_PASS = {"verdict": "pass", "summary": "All criteria evidenced", "checks": [
    {"criterion": "Plan exists", "passed": True, "evidence": "s3 output"}], "issues": []}


class FakeProvider:
    """Scriptable provider. `handler` decides each response; all requests are recorded."""

    name = "fake"
    default_model = "fake-1"

    def __init__(self, handler: Handler | None = None):
        self.requests: list[LLMRequest] = []
        self._lock = threading.Lock()
        self.handler = handler or self.default_handler

    @staticmethod
    def default_handler(req: LLMRequest) -> LLMResult:
        k = kind_of(req)
        if k == "plan":
            return result(DEFAULT_PLAN)
        if k == "synthesize":
            return result(SYNTHESIS)
        if k == "verify":
            return result(AUDIT_PASS)
        if k == "chat":
            return result(text=f"Echo: {req.messages[-1].content}")
        title = req.messages[0].content.split("Your step: ", 1)[1].split("\n", 1)[0]
        out = specialist_output(f"Output of {title}")
        return final(out) if is_step_schema(req) else result(out)

    def generate(self, req: LLMRequest) -> LLMResult:
        with self._lock:
            self.requests.append(req)
        return self.handler(req)

    def stream(self, req: LLMRequest) -> Iterator[StreamChunk]:
        res = self.generate(req)
        for word in res.text.split(" "):
            yield StreamChunk(text=word + " ")
        yield StreamChunk(done=True, result=res)


class RecordingSMTP:
    """Stands in for smtplib.SMTP: records messages instead of sending them."""

    sent: list = []
    logins: list = []
    fail_login = False

    def __init__(self, host=None, port=None, timeout=None, **_):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **_):
        pass

    def login(self, user, password):
        import smtplib

        if RecordingSMTP.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        RecordingSMTP.logins.append((user, password))

    def noop(self):
        return 250, b"OK"

    def send_message(self, msg):
        RecordingSMTP.sent.append(msg)
        return {}

    def quit(self):
        pass

    def close(self):
        pass
