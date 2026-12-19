"""Connector adapters against simulated HTTP/SMTP, and the credential encryption they rely on."""

from __future__ import annotations

import json

import httpx
import pytest

from nexus.core import secretbox
from nexus.core.config import get_settings
from nexus.integrations import base, email_smtp, github, slack, web_search
from nexus.integrations.base import IntegrationAuthFailed, Resolved, check_base_url
from nexus.tools.base import ToolContext, ToolError
from tests.fakes import RecordingSMTP


@pytest.fixture()
def http(monkeypatch):
    """Route connector HTTP to a handler; records every request."""
    state = {"handler": None, "requests": []}

    def transport(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        return state["handler"](request)

    monkeypatch.setattr(base, "client_factory",
                        lambda **kw: httpx.Client(transport=httpx.MockTransport(transport), **kw))
    return state


def ctx(connector, config, secrets) -> ToolContext:
    return ToolContext(db=None, workspace_id=None, task_id=None, agent_name="a", owner_user_id=None,
                       idempotency_key="k", integration=Resolved(connector=connector, config=config, secrets=secrets,
                                                                  scopes=[]))


# ---------------------------------------------------------------- secret box

def test_secretbox_roundtrip_hides_plaintext_and_rotates(monkeypatch):
    s = get_settings()
    from cryptography.fernet import Fernet

    a, b, c = (Fernet.generate_key().decode() for _ in range(3))
    monkeypatch.setattr(s, "secrets_key", a)
    token = secretbox.encrypt({"api_key": "sk-very-secret-value"})
    assert "sk-very-secret-value" not in token
    assert secretbox.decrypt(token) == {"api_key": "sk-very-secret-value"}
    monkeypatch.setattr(s, "secrets_key", f"{b},{a}")  # new key first, old key still decrypts
    assert secretbox.decrypt(token)["api_key"] == "sk-very-secret-value"
    rotated = secretbox.rotate(token)
    monkeypatch.setattr(s, "secrets_key", b)
    assert secretbox.decrypt(rotated)["api_key"] == "sk-very-secret-value"
    with pytest.raises(secretbox.SecretsUnavailable):
        secretbox.decrypt(token)  # only the retired key could read it
    monkeypatch.setattr(s, "secrets_key", c)
    with pytest.raises(secretbox.SecretsUnavailable):
        secretbox.decrypt(rotated)


def test_secretbox_derived_key_is_stable_and_rejects_malformed_keys(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "secrets_key", None)
    token = secretbox.encrypt({"x": "1"})
    assert secretbox.decrypt(token) == {"x": "1"} and len(secretbox.key_id()) == 12
    monkeypatch.setattr(s, "secrets_key", "not-a-fernet-key")
    with pytest.raises(ValueError):
        secretbox.encrypt({"x": "1"})


def test_base_url_rules():
    assert check_base_url("https://search.example.com/") == "https://search.example.com"
    assert check_base_url("http://localhost:8888") == "http://localhost:8888"
    for bad in ("http://search.example.com", "ftp://x.com", "https://u:p@x.com", "https://x.com/?q=1", "javascript:x"):
        with pytest.raises(ValueError):
            check_base_url(bad)


# ---------------------------------------------------------------- web search

def test_brave_search_maps_results_and_drops_unsafe_links(http):
    http["handler"] = lambda r: httpx.Response(200, json={"web": {"results": [
        {"title": "<b>NEXUS</b> &amp; co", "url": "https://a.example/1", "description": "first <em>hit</em>"},
        {"title": "evil", "url": "javascript:alert(1)", "description": "x"},
        {"title": "", "url": "https://b.example/2", "description": "second"},
    ]}})
    out = web_search.handle(ctx("web_search", {"provider": "brave"}, {"api_key": "bk"}),
                            web_search.WebSearchInput(query="nexus ai", count=5))
    req = http["requests"][0]
    assert req.url.host == "api.search.brave.com" and req.headers["X-Subscription-Token"] == "bk"
    assert req.url.params["q"] == "nexus ai" and req.url.params["count"] == "5"
    assert [r.url for r in out.results] == ["https://a.example/1", "https://b.example/2"]
    assert out.results[0].title == "NEXUS & co" and out.results[0].snippet == "first hit"
    assert out.results[1].title == "https://b.example/2"


def test_tavily_and_searxng_requests(http):
    http["handler"] = lambda r: httpx.Response(200, json={"results": [{"title": "T", "url": "https://t.example",
                                                                        "content": "c"}]})
    out = web_search.search({"provider": "tavily"}, {"api_key": "tv"}, "q", 3)
    req = http["requests"][-1]
    assert req.method == "POST" and req.headers["Authorization"] == "Bearer tv"
    assert json.loads(req.content) == {"query": "q", "max_results": 3, "search_depth": "basic"}
    assert out.results[0].snippet == "c"
    out = web_search.search({"provider": "searxng", "base_url": "http://localhost:8888"}, {}, "q", 3)
    req = http["requests"][-1]
    assert str(req.url).startswith("http://localhost:8888/search") and req.url.params["format"] == "json"
    assert "Authorization" not in req.headers and out.provider == "searxng"


def test_web_search_validation_and_errors(http):
    assert web_search.validate({"provider": "searxng"}, {}) == "Enter the address of your SearXNG server"
    assert "API key is required" in web_search.validate({"provider": "brave"}, {})
    http["handler"] = lambda r: httpx.Response(401, json={})
    with pytest.raises(IntegrationAuthFailed):
        web_search.search({"provider": "brave"}, {"api_key": "bad"}, "q", 1)
    http["handler"] = lambda r: httpx.Response(429, json={})
    with pytest.raises(ToolError) as e:
        web_search.search({"provider": "brave"}, {"api_key": "k"}, "q", 1)
    assert e.value.retryable
    http["handler"] = lambda r: httpx.Response(302, headers={"Location": "https://elsewhere.example"})
    with pytest.raises(ToolError):  # redirects are never followed with credentials attached
        web_search.search({"provider": "brave"}, {"api_key": "k"}, "q", 1)
    assert len([r for r in http["requests"] if r.url.host == "elsewhere.example"]) == 0
    http["handler"] = lambda r: httpx.Response(200, json={"web": {"results": []}})
    assert web_search.test({"provider": "brave"}, {"api_key": "k"}).ok


# ---------------------------------------------------------------- GitHub

CFG = {"repositories": ["acme/web"], "api_base_url": "https://api.github.com"}


def test_github_config_validation_and_allowlist():
    ok = github.GitHubConfig.model_validate({"repositories": [" acme/web ", "ACME/web", "acme/api"]})
    assert ok.repositories == ["acme/web", "acme/api"]
    for bad in (["acme"], ["acme/../x"], ["a/b/c"]):
        with pytest.raises(ValueError):
            github.GitHubConfig.model_validate({"repositories": bad})
    with pytest.raises(ValueError):
        github.GitHubConfig.model_validate({"repositories": ["a/b"], "api_base_url": "http://github.example"})
    assert github.check_args(CFG, "github_list_issues", {"repository": "Acme/Web"}) is None
    assert "not in the GitHub integration's allowed list" in github.check_args(CFG, "x", {"repository": "acme/other"})


def test_github_list_skips_pull_requests_and_create_posts_once(http):
    def handler(r: httpx.Request):
        if r.method == "GET":
            return httpx.Response(200, json=[
                {"number": 1, "title": "Bug", "state": "open", "html_url": "https://github.com/acme/web/issues/1",
                 "user": {"login": "ann"}, "labels": [{"name": "bug"}], "body": "b" * 5000, "created_at": "2026-01-01"},
                {"number": 2, "title": "PR", "pull_request": {}, "state": "open"},
            ])
        return httpx.Response(201, json={"number": 7, "html_url": "https://github.com/acme/web/issues/7"})

    http["handler"] = handler
    c = ctx("github", CFG, {"token": "ghp_x"})
    out = github.list_issues(c, github.ListIssuesInput(repository="ACME/web"))
    req = http["requests"][0]
    assert req.url.path == "/repos/acme/web/issues" and req.headers["Authorization"] == "Bearer ghp_x"
    assert req.headers["X-GitHub-Api-Version"] == github.API_VERSION
    assert [i.number for i in out.issues] == [1] and len(out.issues[0].body) == 2000 and out.issues[0].labels == ["bug"]
    made = github.create_issue(c, github.CreateIssueInput(repository="acme/web", title="New", body="Details"))
    post = http["requests"][-1]
    assert post.method == "POST" and json.loads(post.content) == {"title": "New", "body": "Details"}
    assert made.number == 7 and len(http["requests"]) == 2
    with pytest.raises(ToolError):
        github.create_issue(c, github.CreateIssueInput(repository="acme/secret", title="x"))
    assert len(http["requests"]) == 2


def test_github_connection_test_reports_unreachable_and_read_only_repos(http):
    cfg = {"repositories": ["acme/web", "acme/ro", "acme/gone"], "api_base_url": "https://api.github.com"}

    def handler(r: httpx.Request):
        if r.url.path == "/user":
            return httpx.Response(200, json={"login": "nexus-bot"})
        if r.url.path == "/repos/acme/gone":
            return httpx.Response(404, json={"message": "Not Found"})
        push = r.url.path == "/repos/acme/web"
        return httpx.Response(200, json={"permissions": {"pull": True, "push": push}})

    http["handler"] = handler
    res = github.test(cfg, {"token": "t"})
    assert not res.ok and "acme/gone" in res.detail
    cfg["repositories"] = ["acme/web", "acme/ro"]
    res = github.test(cfg, {"token": "t"})
    assert res.ok and "nexus-bot" in res.detail and "Read-only on acme/ro" in res.detail
    http["handler"] = lambda r: httpx.Response(401, json={})
    assert not github.test(cfg, {"token": "bad"}).ok


# ---------------------------------------------------------------- Slack

HOOK = "https://hooks.slack.com/services/T000/B000/abcDEF123"


def test_slack_webhook_validation_and_post(http):
    assert slack.validate({}, {"webhook_url": "https://evil.example/services/a/b/c"})
    assert slack.validate({}, {"webhook_url": HOOK}) is None
    http["handler"] = lambda r: httpx.Response(200, text="ok")
    out = slack.handle(ctx("slack", {"channel_label": "#ops"}, {"webhook_url": HOOK}), slack.SlackPostInput(text="hi"))
    assert out.posted and out.channel == "#ops" and json.loads(http["requests"][0].content) == {"text": "hi"}
    http["handler"] = lambda r: httpx.Response(200, text="invalid_payload")
    with pytest.raises(ToolError):
        slack.post({"webhook_url": HOOK}, "hi")
    http["handler"] = lambda r: httpx.Response(200, text="ok")
    assert slack.test({"channel_label": "#ops"}, {"webhook_url": HOOK}).ok
    assert "NEXUS connection test" in json.loads(http["requests"][-1].content)["text"]


# ---------------------------------------------------------------- SMTP

def test_smtp_connection_test_signs_in_and_never_sends(monkeypatch):
    RecordingSMTP.sent, RecordingSMTP.logins, RecordingSMTP.fail_login = [], [], False
    monkeypatch.setattr(email_smtp, "smtp_client", RecordingSMTP)
    cfg = {"host": "smtp.example.com", "port": 587, "security": "starttls", "username": "bot",
           "from_address": "bot@example.com"}
    res = email_smtp.test(cfg, {"password": "pw"})
    assert res.ok and "No message was sent" in res.detail
    assert RecordingSMTP.logins == [("bot", "pw")] and RecordingSMTP.sent == []
    RecordingSMTP.fail_login = True
    try:
        res = email_smtp.test(cfg, {"password": "wrong"})
    finally:
        RecordingSMTP.fail_login = False
    assert not res.ok and "rejected the user name or password" in res.detail
    with pytest.raises(ValueError):
        email_smtp.SMTPConfig.model_validate({**cfg, "host": "smtp.example.com\r\nRCPT"})
