"""Goal -> plan -> delegate -> execute -> synthesize, through the real API, worker and database."""

from sqlalchemy import select

from nexus.ai.providers import LLMTransientError
from nexus.db.session import SessionLocal
from nexus.models import AgentExecution, AuditLog
from tests.conftest import CSRF, STRONG_PW, bearer
from tests.fakes import DEFAULT_PLAN, FakeProvider, kind_of, result

GOAL = {"title": "Open a coffee shop", "objective": "Plan the launch of a coffee shop in Leeds",
        "success_criteria": ["Plan exists"]}


def _create(client, token, **over):
    r = client.post("/api/v1/goals", json={**GOAL, **over}, headers=bearer(token))
    assert r.status_code == 201, r.text
    return r.json()


def _goal(client, token, gid):
    return client.get(f"/api/v1/goals/{gid}", headers=bearer(token)).json()


def test_full_goal_lifecycle(client, owner, fake_llm, worker):
    tok = owner["access_token"]
    g = _create(client, tok)
    assert g["status"] == "planning" and g["tasks"][0]["kind"] == "plan"

    worker.run_until_idle()
    g = _goal(client, tok, g["id"])
    assert g["status"] == "planned", g["status_reason"]
    steps = [t for t in g["tasks"] if t["kind"] == "execute"]
    assert [s["agent_name"] for s in steps] == ["research", "operations", "business"]
    assert all(s["status"] == "planned" for s in steps)  # nothing runs before the user reviews the plan
    s3 = next(s for s in steps if s["step_key"] == "s3")
    assert len(s3["depends_on"]) == 2

    r = client.post(f"/api/v1/goals/{g['id']}/start", headers=bearer(tok))
    assert r.json()["status"] == "running"
    worker.run_until_idle()
    g = _goal(client, tok, g["id"])
    assert g["status"] == "verified", g["status_reason"]
    assert g["final_report"]["criteria"][0]["met"] is True
    assert g["progress"] == {"steps_total": 3, "steps_done": 3, "percent": 100}

    # Dependent step received its inputs as untrusted data, after both dependencies.
    step_reqs = [r for r in fake_llm.requests if kind_of(r) == "execute"]
    business = next(r for r in step_reqs if "Your step: Business plan" in r.messages[0].content)
    assert '<untrusted_data source="output_of:Market research">' in business.messages[0].content
    assert "Output of Ops schedule" in business.messages[0].content
    assert step_reqs.index(business) == 2

    # Every action is traceable: task timeline, agent executions and audit trail.
    detail = client.get(f"/api/v1/tasks/{s3['id']}", headers=bearer(tok)).json()
    assert [e["to_status"] for e in detail["events"] if e["event_type"] != "created"][-2:] == ["completed", "verified"]
    assert detail["executions"][0]["status"] == "succeeded"
    db = SessionLocal()
    assert db.query(AgentExecution).count() == 6  # plan + 3 steps + synthesis + verification
    actions = {a.action for a in db.scalars(select(AuditLog))}
    assert {"goal.create", "goal.start", "task.plan", "task.execute", "task.synthesize", "task.verify"} <= actions
    db.close()


def test_auto_start_without_review(client, owner, fake_llm, worker):
    g = _create(client, owner["access_token"], require_plan_review=False)
    worker.run_until_idle()
    assert _goal(client, owner["access_token"], g["id"])["status"] == "verified"


def test_clarification_round_trip(client, owner, worker):
    calls = {"n": 0}

    def handler(req):
        if kind_of(req) == "plan":
            calls["n"] += 1
            if calls["n"] == 1:
                return result({"understanding": "?", "clarifications_needed": ["Which city?"], "steps": []})
        return FakeProvider.default_handler(req)

    from nexus.ai.providers import set_provider_factory

    fake = FakeProvider(handler)
    set_provider_factory(lambda name=None: fake)
    try:
        tok = owner["access_token"]
        g = _create(client, tok)
        worker.run_until_idle()
        g = _goal(client, tok, g["id"])
        assert g["status"] == "blocked" and g["plan"]["clarifications_needed"] == ["Which city?"]
        r = client.post(f"/api/v1/goals/{g['id']}/clarify",
                        json={"answers": [{"question": "Which city?", "answer": "Leeds"}]}, headers=bearer(tok))
        assert r.status_code == 200 and r.json()["status"] == "planning"
        worker.run_until_idle()
        assert _goal(client, tok, g["id"])["status"] == "planned"
        replan = [r for r in fake.requests if kind_of(r) == "plan"][-1]
        assert "A: Leeds" in replan.messages[0].content
    finally:
        set_provider_factory(None)


def test_invalid_plan_is_retried_then_fails(client, owner, worker):
    from nexus.ai.providers import set_provider_factory

    bad = {**DEFAULT_PLAN, "steps": [{**DEFAULT_PLAN["steps"][0], "agent": "security_policy"}]}
    fake = FakeProvider(lambda req: result(bad) if kind_of(req) == "plan" else FakeProvider.default_handler(req))
    set_provider_factory(lambda name=None: fake)
    try:
        g = _create(client, owner["access_token"])
        worker.run_until_idle()
        g = _goal(client, owner["access_token"], g["id"])
        assert g["status"] == "failed" and "cannot be assigned" in g["status_reason"]
        assert g["tasks"][0]["attempts"] == 3  # bounded retries
        assert not [t for t in g["tasks"] if t["kind"] == "execute"]
    finally:
        set_provider_factory(None)


def test_no_provider_configured_fails_clearly(client, owner, worker):
    g = _create(client, owner["access_token"])
    worker.run_until_idle()
    g = _goal(client, owner["access_token"], g["id"])
    assert g["status"] == "failed"
    assert "No AI provider is configured" in g["tasks"][0]["error"]
    assert g["tasks"][0]["attempts"] == 1  # configuration errors are not retried


def test_failed_agent_does_not_corrupt_state_and_retry_recovers(client, owner, worker):
    from nexus.ai.providers import set_provider_factory

    state = {"ops_broken": True}

    def handler(req):
        if kind_of(req) == "execute" and "Your step: Ops schedule" in req.messages[0].content and state["ops_broken"]:
            raise LLMTransientError("upstream overloaded")
        return FakeProvider.default_handler(req)

    fake = FakeProvider(handler)
    set_provider_factory(lambda name=None: fake)
    try:
        tok = owner["access_token"]
        g = _create(client, tok, require_plan_review=False)
        worker.run_until_idle()
        g = _goal(client, tok, g["id"])
        by = {t["step_key"]: t for t in g["tasks"] if t["kind"] == "execute"}
        assert by["s1"]["status"] == "completed" and by["s1"]["output"]["summary"] == "Output of Market research"
        assert by["s2"]["status"] == "failed" and by["s2"]["attempts"] == 3 and by["s2"]["output"] is None
        assert by["s3"]["status"] == "queued"  # dependent step never started
        assert g["status"] == "failed" and "Ops schedule" in g["status_reason"]

        state["ops_broken"] = False
        r = client.post(f"/api/v1/tasks/{by['s2']['id']}/retry", headers=bearer(tok))
        assert r.status_code == 200 and r.json()["status"] == "queued"
        worker.run_until_idle()
        assert _goal(client, tok, g["id"])["status"] == "verified"
    finally:
        set_provider_factory(None)


def test_cancel_goal_stops_pending_work(client, owner, fake_llm, worker):
    tok = owner["access_token"]
    g = _create(client, tok)
    worker.run_until_idle()
    client.post(f"/api/v1/goals/{g['id']}/start", headers=bearer(tok))
    r = client.post(f"/api/v1/goals/{g['id']}/cancel", headers=bearer(tok))
    assert r.json()["status"] == "cancelled"
    before = len(fake_llm.requests)
    worker.run_until_idle()
    assert len(fake_llm.requests) == before
    assert all(t["status"] in {"cancelled", "completed"} for t in _goal(client, tok, g["id"])["tasks"])


def test_pause_and_resume(client, owner, fake_llm, worker):
    tok = owner["access_token"]
    g = _create(client, tok, require_plan_review=False)
    client.post(f"/api/v1/goals/{g['id']}/pause", headers=bearer(tok))
    worker.run_until_idle()
    assert fake_llm.requests == []
    client.post(f"/api/v1/goals/{g['id']}/resume", headers=bearer(tok))
    worker.run_until_idle()
    assert _goal(client, tok, g["id"])["status"] == "verified"


def test_disabled_agent_cannot_run(client, owner, fake_llm, worker):
    tok = owner["access_token"]
    assert client.patch("/api/v1/agents/research", json={"enabled": False}, headers=bearer(tok)).status_code == 200
    g = _create(client, tok, require_plan_review=False)
    worker.run_until_idle()
    tasks = {t["step_key"]: t for t in _goal(client, tok, g["id"])["tasks"]}
    assert tasks["s1"]["status"] == "failed" and "disabled" in tasks["s1"]["error"]


def test_member_cannot_retry_or_manage_agents(client, owner, fake_llm, worker):
    client.post("/api/v1/users", json={"email": "m@example.com", "display_name": "m", "password": STRONG_PW,
                                       "role": "member"}, headers=bearer(owner["access_token"]))
    tok = client.post("/api/v1/auth/login", json={"email": "m@example.com", "password": STRONG_PW}, headers=CSRF).json()["access_token"]
    client.cookies.clear()
    g = _create(client, tok)
    plan_task = g["tasks"][0]["id"]
    assert client.post(f"/api/v1/tasks/{plan_task}/cancel", headers=bearer(tok)).status_code == 403
    assert client.patch("/api/v1/agents/research", json={"enabled": False}, headers=bearer(tok)).status_code == 403


def test_agents_list_and_live_map(client, owner, fake_llm, worker):
    tok = owner["access_token"]
    agents = client.get("/api/v1/agents", headers=bearer(tok)).json()
    names = {a["name"] for a in agents}
    assert names == {"orchestrator", "research", "business", "operations", "developer", "communications",
                     "data_analyst", "security_policy", "auditor"}
    assert {a["name"]: a["allowed_tools"] for a in agents}["orchestrator"] == []  # orchestrator never uses tools
    m = client.get("/api/v1/agents/map", headers=bearer(tok)).json()
    assert not [e for e in m["edges"] if not e["structural"]]  # no fake activity
    structural = {(e["source"], e["target"], e["kind"]) for e in m["edges"]}
    # Tool-using agents reach the gateway only through the policy gate.
    assert ("research", "security_policy", "action_request") in structural
    assert not [e for e in m["edges"] if e["target"] == "tool_gateway" and e["source"] != "security_policy"]

    _create(client, tok, require_plan_review=False)
    worker.run_until_idle()
    m = client.get("/api/v1/agents/map", headers=bearer(tok)).json()
    live = [e for e in m["edges"] if e["kind"] == "delegation" and not e["structural"]]
    assert {e["target"] for e in live} == {"research", "operations", "business"}
    assert all(e["task_id"] and e["status"] == "verified" for e in live)
    research = client.get("/api/v1/agents/research", headers=bearer(tok)).json()
    assert research["stats"]["succeeded"] == 1 and research["status"] == "idle"


def test_goals_and_tasks_are_tenant_isolated(client, owner, fake_llm):
    from nexus.core.security import hash_password
    from nexus.models import User, Workspace
    from nexus.services.rbac import get_system_role

    g = _create(client, owner["access_token"])
    db = SessionLocal()
    ws = Workspace(name="Other", settings={})
    db.add(ws)
    db.flush()
    db.add(User(workspace_id=ws.id, email="b@other.com", display_name="B", password_hash=hash_password(STRONG_PW),
                role_id=get_system_role(db, "owner").id, status="active"))
    db.commit()
    db.close()
    tok_b = client.post("/api/v1/auth/login", json={"email": "b@other.com", "password": STRONG_PW}, headers=CSRF).json()["access_token"]
    client.cookies.clear()
    assert client.get(f"/api/v1/goals/{g['id']}", headers=bearer(tok_b)).status_code == 404
    assert client.get(f"/api/v1/tasks/{g['tasks'][0]['id']}", headers=bearer(tok_b)).status_code == 404
    assert client.post(f"/api/v1/goals/{g['id']}/cancel", headers=bearer(tok_b)).status_code == 404
    assert client.get("/api/v1/goals", headers=bearer(tok_b)).json()["total"] == 0
