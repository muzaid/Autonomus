from tests.conftest import CSRF, STRONG_PW, bearer, bootstrap


def test_status_before_and_after_bootstrap(client):
    assert client.get("/api/v1/auth/status").json()["initialised"] is False
    bootstrap(client)
    assert client.get("/api/v1/auth/status").json()["initialised"] is True


def test_bootstrap_only_once(client):
    bootstrap(client)
    r = client.post(
        "/api/v1/auth/bootstrap",
        json={"workspace_name": "X", "email": "x@example.com", "display_name": "X", "password": STRONG_PW},
        headers=CSRF,
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "already_bootstrapped"


def test_bootstrap_token_enforced_when_configured(client, monkeypatch):
    from nexus.core.config import get_settings

    monkeypatch.setattr(get_settings(), "bootstrap_token", "s3cret-token")
    body = {"workspace_name": "X", "email": "x@example.com", "display_name": "X", "password": STRONG_PW}
    assert client.post("/api/v1/auth/bootstrap", json=body, headers=CSRF).status_code == 403
    body["bootstrap_token"] = "s3cret-token"
    assert client.post("/api/v1/auth/bootstrap", json=body, headers=CSRF).status_code == 201


def test_weak_password_rejected_without_echo(client):
    r = client.post(
        "/api/v1/auth/bootstrap",
        json={"workspace_name": "X", "email": "x@example.com", "display_name": "X", "password": "Qz9pw"},
        headers=CSRF,
    )
    assert r.status_code == 422
    assert "Qz9pw" not in r.text  # submitted values are never echoed back


def test_login_success_and_me(client, owner):
    r = client.post("/api/v1/auth/login", json={"email": "owner@example.com", "password": STRONG_PW}, headers=CSRF)
    assert r.status_code == 200
    data = r.json()
    assert "password" not in r.text.lower().replace("password_change", "")
    me = client.get("/api/v1/auth/me", headers=bearer(data["access_token"])).json()
    assert me["email"] == "owner@example.com"
    assert me["role"] == "owner"
    assert "approvals:decide" in me["permissions"]


def test_login_failures_are_uniform_and_audited(client, owner):
    bad_pw = client.post("/api/v1/auth/login", json={"email": "owner@example.com", "password": "nope"}, headers=CSRF)
    no_user = client.post("/api/v1/auth/login", json={"email": "ghost@example.com", "password": "nope"}, headers=CSRF)
    assert bad_pw.status_code == no_user.status_code == 401
    assert bad_pw.json()["error"]["message"] == no_user.json()["error"]["message"]
    events = client.get(
        "/api/v1/audit/events?action=auth.login&outcome=failure", headers=bearer(owner["access_token"])
    ).json()
    assert events["total"] >= 1  # workspace-scoped failure for the known user


def test_unauthenticated_requests_rejected(client, owner):
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/users").status_code == 401
    assert client.get("/api/v1/auth/me", headers=bearer("garbage")).status_code == 401


def test_cookie_auth_requires_csrf_header_for_unsafe_methods(client):
    bootstrap(client)  # sets httpOnly cookies on the client
    assert client.get("/api/v1/auth/me").status_code == 200  # safe method via cookie
    r = client.patch("/api/v1/users/me", json={"display_name": "New"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert client.patch("/api/v1/users/me", json={"display_name": "New"}, headers=CSRF).status_code == 200


def test_login_requires_csrf_header(client, owner):
    r = client.post("/api/v1/auth/login", json={"email": "owner@example.com", "password": STRONG_PW})
    assert r.status_code == 403


def test_refresh_rotates_and_old_refresh_token_is_single_use(client):
    bootstrap(client)
    old_refresh = client.cookies.get("nexus_refresh")
    r = client.post("/api/v1/auth/refresh", headers=CSRF)
    assert r.status_code == 200
    new_refresh = client.cookies.get("nexus_refresh")
    assert new_refresh and new_refresh != old_refresh
    client.cookies.clear()
    client.cookies.set("nexus_refresh", old_refresh, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh", headers=CSRF).status_code == 401


def test_logout_revokes_session(client, owner):
    token = owner["access_token"]
    assert client.post("/api/v1/auth/logout", headers=bearer(token)).status_code == 204
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401


def test_password_change_revokes_other_sessions(client, owner):
    other = client.post(
        "/api/v1/auth/login", json={"email": "owner@example.com", "password": STRONG_PW}, headers=CSRF
    ).json()["access_token"]
    client.cookies.clear()
    r = client.post(
        "/api/v1/users/me/password",
        json={"current_password": STRONG_PW, "new_password": "Another-Strong-99-pass"},
        headers=bearer(owner["access_token"]),
    )
    assert r.status_code == 204
    assert client.get("/api/v1/auth/me", headers=bearer(other)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=bearer(owner["access_token"])).status_code == 200


def test_login_rate_limited(client, owner, monkeypatch):
    from nexus.core.config import get_settings

    monkeypatch.setattr(get_settings(), "login_rate_limit", 3)
    codes = [
        client.post("/api/v1/auth/login", json={"email": "owner@example.com", "password": "x"}, headers=CSRF).status_code
        for _ in range(5)
    ]
    assert codes[:3] == [401, 401, 401]
    assert codes[3:] == [429, 429]
