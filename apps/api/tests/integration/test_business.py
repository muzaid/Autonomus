"""Business Hub: profile, KPIs and targets, the deal pipeline, the weekly report, permissions and the
agents' read-only snapshot."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from nexus.db.session import SessionLocal
from nexus.models import DealStageChange, KnowledgeDocument
from tests.conftest import bearer
from tests.security.test_tools_and_approvals import _goal, _user, scripted


def _kpi(client, tok, **over):
    body = {"name": "Monthly revenue", "unit": "USD", "direction": "up", "target": 10000, "cadence": "monthly", **over}
    r = client.post("/api/v1/business/kpis", json=body, headers=bearer(tok))
    assert r.status_code == 201, r.text
    return r.json()


def _value(client, tok, kid, value, days_ago=0, note=""):
    when = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()
    r = client.post(f"/api/v1/business/kpis/{kid}/values", json={"value": value, "period_end": when, "note": note},
                    headers=bearer(tok))
    assert r.status_code == 201, r.text
    return r.json()


def _deal(client, tok, **over):
    body = {"title": "Acme rollout", "company": "Acme", "contact_email": "buyer@acme.example", "value": 5000,
            "currency": "USD", **over}
    r = client.post("/api/v1/business/deals", json=body, headers=bearer(tok))
    assert r.status_code == 201, r.text
    return r.json()


def test_profile_round_trip_and_secret_guard(client, owner):
    tok = owner["access_token"]
    assert client.get("/api/v1/business/profile", headers=bearer(tok)).json()["set"] is False
    r = client.put("/api/v1/business/profile", headers=bearer(tok),
                   json={"business_name": "Acme Bakery", "description": "Sourdough for cafés", "currency": "EUR"})
    assert r.status_code == 200 and r.json()["business_name"] == "Acme Bakery" and r.json()["currency"] == "EUR"
    bad = client.put("/api/v1/business/profile", headers=bearer(tok), json={"description": "api_key: sk-abcdef1234567890XYZ"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "secret_detected"


def test_kpi_status_follows_target_direction_and_history(client, owner):
    tok = owner["access_token"]
    rev = _kpi(client, tok)
    assert rev["status"] == "no_data"
    _value(client, tok, rev["id"], 8000, days_ago=40)
    k = _value(client, tok, rev["id"], 12000, days_ago=2)
    assert k["status"] == "on_track" and k["change"] == 4000 and [h["value"] for h in k["history"]] == [8000, 12000]
    churn = _kpi(client, tok, name="Churn", unit="%", direction="down", target=3)
    assert _value(client, tok, churn["id"], 4.5)["status"] == "off_track"  # lower is better
    no_target = _kpi(client, tok, name="Visitors", target=None)
    assert _value(client, tok, no_target["id"], 120)["status"] == "no_target"
    future = (datetime.now(UTC) + timedelta(days=10)).isoformat()
    r = client.post(f"/api/v1/business/kpis/{rev['id']}/values", json={"value": 1, "period_end": future}, headers=bearer(tok))
    assert r.status_code == 422
    nan = client.post(f"/api/v1/business/kpis/{rev['id']}/values", content='{"value": NaN}',
                      headers={**bearer(tok), "Content-Type": "application/json"})
    assert nan.status_code == 422


def test_pipeline_moves_are_recorded_and_totals_are_per_currency(client, owner):
    tok = owner["access_token"]
    a = _deal(client, tok)
    _deal(client, tok, title="Globex pilot", company="Globex", value=3000, currency="EUR", stage="qualified")
    overdue = _deal(client, tok, title="Initech", value=None,
                    next_step="Send proposal", next_step_due=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    assert overdue["overdue"] is True
    r = client.patch(f"/api/v1/business/deals/{a['id']}", json={"stage": "won"}, headers=bearer(tok)).json()
    assert r["stage"] == "won" and r["closed_at"] is not None
    reopened = client.patch(f"/api/v1/business/deals/{a['id']}", json={"stage": "negotiation"}, headers=bearer(tok)).json()
    assert reopened["closed_at"] is None
    s = client.get("/api/v1/business/deals", headers=bearer(tok)).json()["summary"]
    assert s["open_count"] == 3 and s["open_value"] == {"USD": 5000.0, "EUR": 3000.0} and s["overdue_next_steps"] == 1
    with SessionLocal() as db:
        moves = [(c.from_stage, c.to_stage) for c in db.scalars(select(DealStageChange)
                 .where(DealStageChange.deal_id == __import__("uuid").UUID(a["id"])).order_by(DealStageChange.changed_at))]
    assert moves == [(None, "lead"), ("lead", "won"), ("won", "negotiation")]
    bad = client.post("/api/v1/business/deals", json={"title": "x", "stage": "maybe"}, headers=bearer(tok))
    assert bad.status_code == 422


def test_weekly_report_uses_only_recorded_facts(client, owner, worker, fake_llm):
    tok = owner["access_token"]
    client.put("/api/v1/business/profile", headers=bearer(tok), json={"business_name": "Acme Bakery"})
    rev = _kpi(client, tok)
    _value(client, tok, rev["id"], 7000, days_ago=20)
    _value(client, tok, rev["id"], 9000, days_ago=1)
    stale = _kpi(client, tok, name="NPS", unit="", target=50)
    _value(client, tok, stale["id"], 55, days_ago=30)
    won = _deal(client, tok, title="Acme rollout", value=5000)
    client.patch(f"/api/v1/business/deals/{won['id']}", json={"stage": "won"}, headers=bearer(tok))
    _deal(client, tok, title="Initech", next_step="Call back",
          next_step_due=(datetime.now(UTC) - timedelta(days=2)).isoformat())
    gid = _goal(client, tok, require_plan_review=True)  # planned and waiting for review after planning
    worker.run_until_idle()
    out = client.get("/api/v1/business/report?days=7", headers=bearer(tok)).json()
    r, md = out["report"], out["markdown"]
    kinds = [d["kind"] for d in r["decisions"]]
    assert "plan_review" in kinds and "kpi" in kinds and "kpi_stale" in kinds and "deal" in kinds
    k = next(x for x in r["kpis"] if x["name"] == "Monthly revenue")
    assert k["status"] == "off_track" and k["change_vs_before"] == 2000 and k["updated_this_period"]
    assert r["pipeline"]["won_value"] == {"USD": 5000.0} and len(r["pipeline"]["new"]) == 2
    assert r["goals"]["started"] == 1 and r["goals"]["active"][0]["id"] == gid
    assert md.startswith("# Weekly operating report — Acme Bakery") and "won: 1 (5,000 USD)" in md
    assert "Monthly revenue**: 9,000 USD (target 10,000 USD) — off track, +2,000 vs before" in md
    assert "Monthly revenue is off target (9,000 vs target 10,000)" in md
    saved = client.post("/api/v1/business/report/save", headers=bearer(tok)).json()
    with SessionLocal() as db:
        doc = db.get(KnowledgeDocument, __import__("uuid").UUID(saved["document_id"]))
        assert doc.status == "draft" and doc.meta["kind"] == "report" and "Decisions needed" in doc.text_content
    ov = client.get("/api/v1/business/overview", headers=bearer(tok)).json()
    assert any(d["kind"] == "report" for d in ov["drafts"]) and ov["pipeline"]["open_count"] == 1


def test_permissions_members_record_but_cannot_define(client, owner):
    tok = owner["access_token"]
    member = _user(client, tok, "m@example.com", "member")
    kpi = _kpi(client, tok)
    assert client.post("/api/v1/business/kpis", json={"name": "x"}, headers=bearer(member)).status_code == 403
    assert client.put("/api/v1/business/profile", json={"business_name": "x"}, headers=bearer(member)).status_code == 403
    assert _value(client, member, kpi["id"], 5)["latest"]["value"] == 5
    d = _deal(client, member)
    assert client.patch(f"/api/v1/business/deals/{d['id']}", json={"stage": "qualified"}, headers=bearer(member)).status_code == 200
    assert client.delete(f"/api/v1/business/deals/{d['id']}", headers=bearer(member)).status_code == 403
    assert client.delete(f"/api/v1/business/deals/{d['id']}", headers=bearer(tok)).status_code == 204


def test_agents_read_a_snapshot_without_contact_details(client, owner, worker):
    tok = owner["access_token"]
    client.put("/api/v1/business/profile", headers=bearer(tok), json={"business_name": "Acme Bakery"})
    kpi = _kpi(client, tok)
    _value(client, tok, kpi["id"], 9500)
    _deal(client, tok, contact_name="Jane Buyer", contact_email="jane@acme.example")
    fake = scripted("business", [("business_snapshot", {})])
    _goal(client, tok)
    worker.run_until_idle()
    from tests.fakes import kind_of

    msg = [r for r in fake.requests if kind_of(r) == "execute"][-1].messages[-1].content
    assert "Acme Bakery" in msg and "Monthly revenue" in msg and "Acme rollout" in msg
    assert "jane@acme.example" not in msg and "Jane Buyer" not in msg
    assert '<untrusted_data source="tool_result:business_snapshot">' in msg
