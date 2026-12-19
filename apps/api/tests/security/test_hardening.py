"""Phase 8 hardening: per-user rate limits and step-up error codes."""

from __future__ import annotations

from nexus.core.config import get_settings
from tests.conftest import bearer


def test_per_user_limits_on_work_starting_endpoints(client, owner, fake_llm, monkeypatch):
    monkeypatch.setattr(get_settings(), "user_rate_limit_scale", 0.1)  # goals: 30/min -> 3/min
    tok = owner["access_token"]
    body = {"title": "t", "objective": "o", "require_plan_review": True}
    codes = [client.post("/api/v1/goals", json=body, headers=bearer(tok)).status_code for _ in range(4)]
    assert codes == [201, 201, 201, 429]
    # Other buckets are independent.
    assert client.post("/api/v1/ws/ticket", headers=bearer(tok)).status_code == 200


def test_rejected_step_up_password_has_its_own_code(client, owner):
    r = client.put("/api/v1/integrations/web_search", headers=bearer(owner["access_token"]),
                   json={"config": {"provider": "searxng", "base_url": "http://localhost:8888"},
                         "scopes": ["web.search"], "password": "wrong"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "reauth_failed"


def test_rate_limits_are_shared_through_real_redis(monkeypatch):
    """Two limiter instances (think: two API replicas) share one budget through Redis; if Redis goes
    away, limiting falls back to the process instead of failing open."""
    import os
    import uuid

    import pytest

    from nexus.core.errors import RateLimited
    from nexus.core.ratelimit import RateLimiter

    url = os.environ.get("NEXUS_TEST_REDIS_URL")
    if not url:
        pytest.skip("set NEXUS_TEST_REDIS_URL to run against a real Redis")
    monkeypatch.setattr(get_settings(), "redis_url", url)
    a, b = RateLimiter(), RateLimiter()
    key = f"test:{uuid.uuid4().hex}"
    a.hit(key, limit=3, window_seconds=60)
    b.hit(key, limit=3, window_seconds=60)
    a.hit(key, limit=3, window_seconds=60)
    with pytest.raises(RateLimited):
        b.hit(key, limit=3, window_seconds=60)  # the fourth hit, counted across both instances
    monkeypatch.setattr(get_settings(), "redis_url", "redis://127.0.0.1:1/0")  # nothing listens here
    down = RateLimiter()
    for _ in range(2):
        down.hit("fallback", limit=2, window_seconds=60)
    with pytest.raises(RateLimited):
        down.hit("fallback", limit=2, window_seconds=60)


def test_metrics_are_off_by_default_and_need_the_token(client, owner, monkeypatch):
    assert client.get("/metrics").status_code == 404
    monkeypatch.setattr(get_settings(), "metrics_token", "m" * 32)
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    client.get("/api/v1/users/me", headers=bearer(owner["access_token"]))
    client.get("/api/v1/goals/00000000-0000-0000-0000-000000000000", headers=bearer(owner["access_token"]))
    client.get("/no/such/page")
    r = client.get("/metrics", headers={"Authorization": "Bearer " + "m" * 32})
    assert r.status_code == 200
    body = r.text
    # Routes are labelled by template, never by raw path (no IDs in labels).
    assert 'nexus_http_requests_total{method="GET",route="/api/v1/users/me",status="200"}' in body
    assert 'route="/api/v1/goals/{goal_id}",status="404"' in body and "00000000-0000" not in body
    assert 'route="unmatched"' in body and "/no/such/page" not in body
    assert "nexus_approvals_pending 0.0" in body and "nexus_metrics_database_up 1.0" in body
    assert 'nexus_llm_tokens_total{direction="input"}' in body
    assert owner["access_token"] not in body
