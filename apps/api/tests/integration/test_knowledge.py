"""Memory and knowledge: privacy, secret guard, retention, export, search and the agent tool."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from nexus.ai.providers import set_provider_factory
from nexus.db.base import utcnow
from nexus.db.session import SessionLocal
from nexus.models import AuditLog, Memory
from tests.conftest import CSRF, STRONG_PW, bearer
from tests.fakes import FakeProvider, final, kind_of, result, specialist_output, tool_call


def _login_new(client, owner_tok, email, role="member"):
    client.post("/api/v1/users", json={"email": email, "display_name": "x", "password": STRONG_PW, "role": role},
                headers=bearer(owner_tok))
    tok = client.post("/api/v1/auth/login", json={"email": email, "password": STRONG_PW}, headers=CSRF).json()["access_token"]
    client.cookies.clear()
    return tok


def test_private_memories_are_private_and_shared_ones_are_shared(client, owner):
    tok = owner["access_token"]
    other = _login_new(client, tok, "m@example.com")
    client.post("/api/v1/memory", json={"content": "I prefer short weekly reports"}, headers=bearer(tok))
    client.post("/api/v1/memory", json={"content": "Company fiscal year starts in April", "private": False},
                headers=bearer(tok))
    mine = client.get("/api/v1/memory", headers=bearer(tok)).json()
    theirs = client.get("/api/v1/memory", headers=bearer(other)).json()
    assert mine["total"] == 2
    assert [m["content"] for m in theirs["items"]] == ["Company fiscal year starts in April"]
    # Another member can't edit or delete a shared memory they didn't write.
    shared_id = theirs["items"][0]["id"]
    assert client.patch(f"/api/v1/memory/{shared_id}", json={"content": "x"}, headers=bearer(other)).status_code == 404
    private_id = next(m["id"] for m in mine["items"] if m["private"])
    assert client.delete(f"/api/v1/memory/{private_id}", headers=bearer(other)).status_code == 404


@pytest.mark.parametrize("secret", [
    "my password: Hunter2-is-great",
    "api_key = sk-ant-abcdefghijklmnopqrstuvwx",
    "AKIAIOSFODNN7EXAMPLE is the AWS key",
    "-----BEGIN RSA PRIVATE KEY-----",
    "token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
])
def test_secrets_are_refused(client, owner, secret):
    tok = owner["access_token"]
    r = client.post("/api/v1/memory", json={"content": secret}, headers=bearer(tok))
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_detected"
    assert secret not in r.text
    r = client.post("/api/v1/knowledge/documents", json={"title": "notes", "content": f"ok\n{secret}"}, headers=bearer(tok))
    assert r.status_code == 422


def test_correct_export_and_delete(client, owner):
    tok = owner["access_token"]
    m = client.post("/api/v1/memory", json={"content": "Launch is in May", "kind": "decision"}, headers=bearer(tok)).json()
    r = client.patch(f"/api/v1/memory/{m['id']}", json={"content": "Launch moved to June", "confidence": 0.8},
                     headers=bearer(tok))
    assert r.json()["content"] == "Launch moved to June" and r.json()["confidence"] == 0.8
    exp = client.get("/api/v1/memory/export", headers=bearer(tok)).json()
    assert exp["count"] == 1 and exp["memories"][0]["content"] == "Launch moved to June"
    assert client.delete("/api/v1/memory", headers=bearer(tok)).json() == {"deleted": 1}
    assert client.get("/api/v1/memory", headers=bearer(tok)).json()["total"] == 0
    db = SessionLocal()
    actions = {a.action for a in db.scalars(select(AuditLog))}
    db.close()
    assert {"memory.create", "memory.update", "memory.export", "memory.delete_all"} <= actions


def test_retention_hides_then_purges(client, owner, worker):
    tok = owner["access_token"]
    m = client.post("/api/v1/memory", json={"content": "temporary note", "retention_days": 1}, headers=bearer(tok)).json()
    assert m["expires_at"] is not None
    db = SessionLocal()
    row = db.get(Memory, __import__("uuid").UUID(m["id"]))
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    db.close()
    assert client.get("/api/v1/memory", headers=bearer(tok)).json()["total"] == 0  # hidden immediately
    worker.run_until_idle()  # housekeeping purges it
    db = SessionLocal()
    assert db.query(Memory).count() == 0
    db.close()


def test_documents_and_search(client, owner):
    tok = owner["access_token"]
    d = client.post("/api/v1/knowledge/documents", json={"title": "Pricing policy", "content": "Discounts above 20% need CFO sign-off.",
                                                         "mime_type": "text/markdown"}, headers=bearer(tok)).json()
    client.post("/api/v1/memory", json={"content": "Our biggest customer is Acme"}, headers=bearer(tok))
    res = client.get("/api/v1/knowledge/search?q=discounts CFO", headers=bearer(tok)).json()["results"]
    assert res[0]["type"] == "document" and res[0]["id"] == d["id"] and "CFO" in res[0]["snippet"]
    assert client.get("/api/v1/knowledge/search?q=acme", headers=bearer(tok)).json()["results"][0]["type"] == "memory"
    assert client.get(f"/api/v1/knowledge/documents/{d['id']}", headers=bearer(tok)).json()["text_content"].startswith("Discounts")
    assert client.delete(f"/api/v1/knowledge/documents/{d['id']}", headers=bearer(tok)).status_code == 204
    assert client.get("/api/v1/knowledge/search?q=discounts", headers=bearer(tok)).json()["results"] == []


def test_knowledge_is_tenant_isolated(client, owner):
    from nexus.core.security import hash_password
    from nexus.models import User, Workspace
    from nexus.services.rbac import get_system_role

    tok = owner["access_token"]
    d = client.post("/api/v1/knowledge/documents", json={"title": "Secret plan", "content": "launch codes are fun"},
                    headers=bearer(tok)).json()
    client.post("/api/v1/memory", json={"content": "shared launch fact", "private": False}, headers=bearer(tok))
    db = SessionLocal()
    ws = Workspace(name="Other", settings={})
    db.add(ws)
    db.flush()
    db.add(User(workspace_id=ws.id, email="b@other.com", display_name="B", password_hash=hash_password(STRONG_PW),
                role_id=get_system_role(db, "owner").id, status="active"))
    db.commit()
    db.close()
    other = client.post("/api/v1/auth/login", json={"email": "b@other.com", "password": STRONG_PW}, headers=CSRF).json()["access_token"]
    client.cookies.clear()
    assert client.get(f"/api/v1/knowledge/documents/{d['id']}", headers=bearer(other)).status_code == 404
    assert client.get("/api/v1/knowledge/search?q=launch", headers=bearer(other)).json()["results"] == []
    assert client.get("/api/v1/memory", headers=bearer(other)).json()["total"] == 0


def test_agent_search_tool_sees_owner_scope_only(client, owner, worker):
    tok = owner["access_token"]
    member = _login_new(client, tok, "m@example.com")
    client.post("/api/v1/memory", json={"content": "Owner private: board meets Friday"}, headers=bearer(tok))
    client.post("/api/v1/memory", json={"content": "Member private: board snacks"}, headers=bearer(member))
    plan = {"understanding": "u", "clarifications_needed": [], "steps": [
        {"key": "s1", "title": "Look it up", "agent": "business", "instructions": "go", "depends_on": []}]}

    def handler(req):
        k = kind_of(req)
        if k == "plan":
            return result(plan)
        if k == "execute":
            if not any(m.role == "assistant" for m in req.messages):
                return tool_call("search_knowledge", {"query": "board"})
            return final(specialist_output(req.messages[-1].content[:2000]))
        return FakeProvider.default_handler(req)

    fake = FakeProvider(handler)
    set_provider_factory(lambda name=None: fake)
    try:
        client.post("/api/v1/goals", json={"title": "t", "objective": "o", "require_plan_review": False}, headers=bearer(tok))
        worker.run_until_idle()
    finally:
        set_provider_factory(None)
    tool_result = [r for r in fake.requests if kind_of(r) == "execute"][-1].messages[-1].content
    assert tool_result.startswith('<untrusted_data source="tool_result:search_knowledge">')
    assert "board meets Friday" in tool_result and "snacks" not in tool_result


def test_research_sources_lists_fetched_pages(client, owner, worker, monkeypatch):
    from nexus.tools import web

    monkeypatch.setattr(web, "fetch", lambda url, **k: web.WebFetchOutput(
        url=url, status=200, title="Example", content_type="text/html", text="Example body", truncated=False))
    plan = {"understanding": "u", "clarifications_needed": [], "steps": [
        {"key": "s1", "title": "Read", "agent": "research", "instructions": "go", "depends_on": []}]}

    def handler(req):
        k = kind_of(req)
        if k == "plan":
            return result(plan)
        if k == "execute":
            if not any(m.role == "assistant" for m in req.messages):
                return tool_call("web_fetch", {"url": "https://example.com/"})
            return final(specialist_output("read"))
        return FakeProvider.default_handler(req)

    set_provider_factory(lambda name=None, f=FakeProvider(handler): f)
    try:
        client.post("/api/v1/goals", json={"title": "Research X", "objective": "o", "require_plan_review": False},
                    headers=bearer(owner["access_token"]))
        worker.run_until_idle()
    finally:
        set_provider_factory(None)
    src = client.get("/api/v1/research/sources", headers=bearer(owner["access_token"])).json()["sources"]
    assert src[0]["url"] == "https://example.com/" and src[0]["title"] == "Example" and src[0]["goal_title"] == "Research X"
    m = client.get("/api/v1/agents/map", headers=bearer(owner["access_token"])).json()
    live = [e for e in m["edges"] if not e["structural"] and e.get("tool") == "web_fetch"]
    assert {(e["source"], e["target"]) for e in live} == {("research", "security_policy"), ("security_policy", "tool_gateway")}
