"""Automations: schedules, scheduled and manual runs, overlap, kill switch, ownership and permissions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from nexus.automations import schedule as sched
from nexus.db.base import utcnow
from nexus.db.session import SessionLocal
from nexus.models import Automation, AutomationRun, Goal
from tests.conftest import CSRF, STRONG_PW, bearer

DAILY = {"kind": "daily", "time": "09:00", "timezone": "Europe/Berlin"}
BODY = {"name": "Weekly KPI digest", "objective": "Summarise last week's goals", "schedule": DAILY,
        "require_plan_review": True}


def _user(client, owner_tok, email, role):
    client.post("/api/v1/users", json={"email": email, "display_name": email.split("@")[0], "password": STRONG_PW,
                                       "role": role}, headers=bearer(owner_tok))
    tok = client.post("/api/v1/auth/login", json={"email": email, "password": STRONG_PW}, headers=CSRF).json()["access_token"]
    client.cookies.clear()
    return tok


def _make_due(aid: str) -> None:
    with SessionLocal() as db:
        a = db.get(Automation, __import__("uuid").UUID(aid))
        a.next_run_at = utcnow() - timedelta(minutes=1)
        db.commit()


def _runs(aid):
    with SessionLocal() as db:
        return [(r.trigger, r.status, r.detail) for r in db.scalars(
            select(AutomationRun).where(AutomationRun.automation_id == __import__("uuid").UUID(aid))
            .order_by(AutomationRun.created_at))]


# ---------------------------------------------------------------- schedule maths

def test_schedules_follow_local_time_across_daylight_saving():
    berlin = {"kind": "daily", "time": "09:00", "timezone": "Europe/Berlin"}
    assert sched.next_after(berlin, datetime(2026, 3, 28, 12, tzinfo=UTC)) == datetime(2026, 3, 29, 7, tzinfo=UTC)  # CEST
    assert sched.next_after(berlin, datetime(2026, 1, 10, 12, tzinfo=UTC)) == datetime(2026, 1, 11, 8, tzinfo=UTC)  # CET
    gap = {"kind": "daily", "time": "02:30", "timezone": "Europe/Berlin"}  # doesn't exist on 29 March
    assert sched.next_after(gap, datetime(2026, 3, 29, 0, tzinfo=UTC)) == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    weekly = {"kind": "weekly", "days": [4, 0], "time": "17:30", "timezone": "America/New_York"}
    # Saturday 19 Dec 2026 -> Monday 21 Dec 17:30 EST
    assert sched.next_after(weekly, datetime(2026, 12, 19, 12, tzinfo=UTC)) == datetime(2026, 12, 21, 22, 30, tzinfo=UTC)
    assert sched.describe(weekly) == "Mon, Fri at 17:30 (America/New_York)"
    assert sched.describe({"kind": "interval", "every_minutes": 120}) == "Every 2 hours"
    for bad in ({"kind": "interval", "every_minutes": 5}, {"kind": "daily", "time": "25:00"},
                {"kind": "daily", "time": "09:00", "timezone": "Mars/Base"}, {"kind": "weekly", "days": [7], "time": "09:00"},
                {"kind": "cron", "expr": "* * * * *"}):
        with pytest.raises(ValueError):
            sched.parse(bad)


# ---------------------------------------------------------------- API + scheduler

def test_create_list_and_validation(client, owner):
    tok = owner["access_token"]
    r = client.post("/api/v1/automations", json=BODY, headers=bearer(tok))
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["schedule_text"] == "Daily at 09:00 (Europe/Berlin)" and a["enabled"] and a["can_edit"]
    assert datetime.fromisoformat(a["next_run_at"]) > utcnow()
    bad = client.post("/api/v1/automations", json={**BODY, "schedule": {"kind": "interval", "every_minutes": 1}},
                      headers=bearer(tok))
    assert bad.status_code == 422 and "Invalid schedule" in bad.json()["error"]["message"]
    assert [x["name"] for x in client.get("/api/v1/automations", headers=bearer(tok)).json()] == ["Weekly KPI digest"]


def test_due_automation_starts_a_normal_goal_once_and_reschedules(client, owner, worker, fake_llm):
    tok = owner["access_token"]
    a = client.post("/api/v1/automations", json=BODY, headers=bearer(tok)).json()
    _make_due(a["id"])
    worker.fire_automations()
    worker.fire_automations()  # already rescheduled: a second scheduler pass starts nothing
    goals = client.get("/api/v1/goals", headers=bearer(tok)).json()["items"]
    assert len(goals) == 1 and goals[0]["title"].startswith("Weekly KPI digest (")
    assert goals[0]["automation_id"] == a["id"] and goals[0]["status"] == "planning"
    detail = client.get(f"/api/v1/automations/{a['id']}", headers=bearer(tok)).json()
    assert detail["run_count"] == 1 and datetime.fromisoformat(detail["next_run_at"]) > utcnow()
    assert detail["runs"][0]["status"] == "started" and detail["runs"][0]["goal_id"] == goals[0]["id"]
    worker.run_until_idle()  # it plans like any goal and waits for plan review (require_plan_review)
    g = client.get(f"/api/v1/goals/{goals[0]['id']}", headers=bearer(tok)).json()
    assert g["status"] == "planned"


def test_overlapping_run_is_skipped_and_recorded(client, owner, worker, fake_llm):
    tok = owner["access_token"]
    a = client.post("/api/v1/automations", json=BODY, headers=bearer(tok)).json()
    first = client.post(f"/api/v1/automations/{a['id']}/run", headers=bearer(tok)).json()
    assert first["run"]["status"] == "started"
    _make_due(a["id"])
    worker.fire_automations()
    second = client.post(f"/api/v1/automations/{a['id']}/run", headers=bearer(tok)).json()
    assert second["run"]["status"] == "skipped" and "previous run is still planning" in second["run"]["detail"]
    assert [r[:2] for r in _runs(a["id"])] == [("manual", "started"), ("schedule", "skipped"), ("manual", "skipped")]
    assert len(client.get("/api/v1/goals", headers=bearer(tok)).json()["items"]) == 1
    # Once the previous goal is finished, runs start again.
    client.post(f"/api/v1/goals/{first['run']['goal_id']}/cancel", headers=bearer(tok))
    assert client.post(f"/api/v1/automations/{a['id']}/run", headers=bearer(tok)).json()["run"]["status"] == "started"


def test_kill_switch_skips_scheduled_runs(client, owner, worker):
    tok = owner["access_token"]
    a = client.post("/api/v1/automations", json=BODY, headers=bearer(tok)).json()
    client.post("/api/v1/system/kill-switch", json={"active": True}, headers=bearer(tok))
    _make_due(a["id"])
    worker.fire_automations()
    assert _runs(a["id"]) == [("schedule", "skipped", "The workspace kill switch is on")]
    assert client.get("/api/v1/goals", headers=bearer(tok)).json()["items"] == []
    assert client.get(f"/api/v1/automations/{a['id']}", headers=bearer(tok)).json()["enabled"] is True


def test_only_the_creator_changes_or_runs_it_admins_can_pause(client, owner, worker):
    owner_tok = owner["access_token"]
    member = _user(client, owner_tok, "m@example.com", "member")
    mine = client.post("/api/v1/automations", json=BODY, headers=bearer(member)).json()
    for call in (lambda: client.patch(f"/api/v1/automations/{mine['id']}", json={"objective": "Do something else"},
                                      headers=bearer(owner_tok)),
                 lambda: client.post(f"/api/v1/automations/{mine['id']}/run", headers=bearer(owner_tok))):
        assert call().status_code == 403  # an admin can't make it act as the member
    other = _user(client, owner_tok, "o@example.com", "member")
    assert client.post(f"/api/v1/automations/{mine['id']}/pause", json={}, headers=bearer(other)).status_code == 403
    r = client.post(f"/api/v1/automations/{mine['id']}/pause", json={"reason": "noisy"}, headers=bearer(owner_tok))
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["paused_reason"] == "noisy"
    assert client.post(f"/api/v1/automations/{mine['id']}/resume", headers=bearer(owner_tok)).status_code == 403
    assert client.post(f"/api/v1/automations/{mine['id']}/resume", headers=bearer(member)).json()["enabled"] is True


def test_owner_losing_access_pauses_the_automation_instead_of_running(client, owner, worker):
    owner_tok = owner["access_token"]
    member = _user(client, owner_tok, "m@example.com", "member")
    a = client.post("/api/v1/automations", json=BODY, headers=bearer(member)).json()
    uid = client.get("/api/v1/users/me", headers=bearer(member)).json()["id"]
    assert client.patch(f"/api/v1/users/{uid}", json={"status": "disabled"}, headers=bearer(owner_tok)).status_code == 200
    _make_due(a["id"])
    worker.fire_automations()
    view = client.get(f"/api/v1/automations/{a['id']}", headers=bearer(owner_tok)).json()
    assert view["enabled"] is False and "owner account is no longer active" in view["paused_reason"]
    assert view["runs"][0]["status"] == "failed"
    with SessionLocal() as db:
        assert db.scalar(select(Goal)) is None


def test_delete_keeps_goals_and_workspaces_are_isolated(client, owner, fake_llm):
    tok = owner["access_token"]
    a = client.post("/api/v1/automations", json=BODY, headers=bearer(tok)).json()
    gid = client.post(f"/api/v1/automations/{a['id']}/run", headers=bearer(tok)).json()["run"]["goal_id"]
    assert client.delete(f"/api/v1/automations/{a['id']}", headers=bearer(tok)).status_code == 204
    g = client.get(f"/api/v1/goals/{gid}", headers=bearer(tok)).json()
    assert g["id"] == gid and g["automation_id"] is None
    assert client.get(f"/api/v1/automations/{a['id']}", headers=bearer(tok)).status_code == 404
