"""Single sign-on against a simulated OpenID Connect provider (real RSA keys, JWKS, PKCE)."""

from __future__ import annotations

import base64
import hashlib
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from nexus.core.config import get_settings
from nexus.db.session import SessionLocal
from nexus.models import AuditLog, User
from nexus.services import oidc
from tests.conftest import STRONG_PW, bearer

ISSUER = "https://idp.example.com"
CLIENT = "nexus-web"


class FakeIdP:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.codes: dict[str, dict] = {}
        self.token_requests: list[dict] = []
        self.claims_override: dict = {}
        self.sign_with_other_key = False
        self.alg = "RS256"

    def jwks(self):
        pub = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        return {"keys": [{**pub, "kid": "k1", "use": "sig", "alg": "RS256"}]}

    def authorize(self, url: str, *, sub="user-123", email="owner@example.com", verified=True) -> str:
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q["response_type"] == "code" and q["client_id"] == CLIENT and q["code_challenge_method"] == "S256"
        code = f"code-{len(self.codes)}"
        self.codes[code] = {"nonce": q["nonce"], "challenge": q["code_challenge"], "sub": sub, "email": email,
                            "verified": verified}
        return f"/api/v1/auth/oidc/callback?code={code}&state={q['state']}"

    def handler(self, r: httpx.Request) -> httpx.Response:
        if r.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                                             "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks",
                                             "id_token_signing_alg_values_supported": ["RS256"]})
        if r.url.path == "/jwks":
            return httpx.Response(200, json=self.jwks())
        if r.url.path == "/token":
            form = {k: v[0] for k, v in parse_qs(r.content.decode()).items()}
            self.token_requests.append(form)
            grant = self.codes.pop(form.get("code", ""), None)
            if grant is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if challenge != grant["challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": CLIENT, "sub": grant["sub"], "iat": now, "exp": now + 300,
                      "nonce": grant["nonce"], "email": grant["email"], "email_verified": grant["verified"],
                      "name": "SSO Person", **self.claims_override}
            key = self.other_key if self.sign_with_other_key else self.key
            token = jwt.encode(claims, key, algorithm=self.alg, headers={"kid": "k1"})
            return httpx.Response(200, json={"access_token": "at", "token_type": "Bearer", "id_token": token})
        return httpx.Response(404)


@pytest.fixture()
def idp(monkeypatch):
    fake = FakeIdP()
    s = get_settings()
    monkeypatch.setattr(s, "oidc_issuer", ISSUER)
    monkeypatch.setattr(s, "oidc_client_id", CLIENT)
    monkeypatch.setattr(s, "oidc_client_secret", "client-secret")
    monkeypatch.setattr(s, "oidc_redirect_uri", "http://testserver/api/v1/auth/oidc/callback")
    monkeypatch.setattr(oidc, "client_factory", lambda **kw: httpx.Client(transport=httpx.MockTransport(fake.handler), **kw))
    oidc._cache.clear()
    yield fake
    oidc._cache.clear()


def _sign_in(client, idp, **who):
    start = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    assert start.status_code == 303 and start.headers["location"].startswith(f"{ISSUER}/authorize?")
    assert "samesite=lax" in start.headers["set-cookie"].lower() and "httponly" in start.headers["set-cookie"].lower()
    return client.get(idp.authorize(start.headers["location"], **who), follow_redirects=False)


def test_providers_endpoint_reports_sso(client, idp):
    assert client.get("/api/v1/auth/providers").json()["oidc"]["enabled"] is True


def test_existing_account_signs_in_and_is_linked(client, owner, idp):
    r = _sign_in(client, idp)
    assert r.status_code == 303 and r.headers["location"] == "/app"
    me = client.get("/api/v1/auth/me", headers={"X-Requested-With": "nexus"})  # session cookie from the callback
    assert me.status_code == 200 and me.json()["email"] == "owner@example.com"
    assert idp.token_requests[0]["code_verifier"] and idp.token_requests[0]["redirect_uri"].endswith("/oidc/callback")
    with SessionLocal() as db:
        assert db.scalar(select(User)).identity_subject == f"{ISSUER}|user-123"
    # Later sign-ins match by subject even if the provider's email changes.
    client.cookies.clear()
    r = _sign_in(client, idp, email="renamed@example.com")
    assert r.headers["location"] == "/app"


@pytest.mark.parametrize("tamper, code", [
    ("state", "state_mismatch"),
    ("nonce", "token_invalid"),
    ("audience", "token_invalid"),
    ("expired", "token_invalid"),
    ("wrong_key", "token_invalid"),
    ("hs256", "token_invalid"),
    ("no_cookie", "state_missing"),
    ("replay_code", "code_rejected"),
])
def test_tampered_or_replayed_sign_ins_are_refused(client, owner, idp, tamper, code):
    start = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    cb = idp.authorize(start.headers["location"])
    if tamper == "state":
        cb = cb.replace("state=", "state=x")
    elif tamper == "nonce":
        idp.claims_override = {"nonce": "attacker-nonce"}
    elif tamper == "audience":
        idp.claims_override = {"aud": "another-app"}
    elif tamper == "expired":
        idp.claims_override = {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200}
    elif tamper == "wrong_key":
        idp.sign_with_other_key = True
    elif tamper == "hs256":
        idp.alg, idp.key = "HS256", "x" * 64  # an attacker-chosen shared secret instead of the provider's key
    elif tamper == "no_cookie":
        client.cookies.clear()
    elif tamper == "replay_code":
        assert client.get(cb, follow_redirects=False).headers["location"] == "/app"
        client.cookies.clear()
        start = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        cb = cb.split("&state=")[0] + f"&state={state}"  # the already-used code with a fresh state
    r = client.get(cb, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/login?sso_error={code}", r.headers["location"]
    assert client.get("/api/v1/auth/me", headers={"X-Requested-With": "nexus"}).status_code == 401 or tamper == "replay_code"
    with SessionLocal() as db:
        fail = db.scalar(select(AuditLog).where(AuditLog.action == "auth.login", AuditLog.outcome == "failure")
                         .order_by(AuditLog.created_at.desc()))
        assert fail.details["code"] == code


def test_unknown_unverified_and_disallowed_people_are_refused(client, owner, idp, monkeypatch):
    assert _sign_in(client, idp, sub="new-1", email="stranger@example.com").headers["location"] == "/login?sso_error=no_account"
    client.cookies.clear()
    assert _sign_in(client, idp, sub="new-2", verified=False).headers["location"] == "/login?sso_error=email_unverified"
    client.cookies.clear()
    monkeypatch.setattr(get_settings(), "oidc_allowed_domains", ["acme.example"])
    assert _sign_in(client, idp, sub="new-3").headers["location"] == "/login?sso_error=domain_not_allowed"


def test_account_linked_to_another_identity_cannot_be_taken_over(client, owner, idp):
    assert _sign_in(client, idp, sub="real-owner").headers["location"] == "/app"
    client.cookies.clear()
    # A different identity at the same provider claiming the same (verified) email.
    assert _sign_in(client, idp, sub="impostor").headers["location"] == "/login?sso_error=identity_conflict"


def test_auto_create_makes_a_member_and_disabled_accounts_stay_out(client, owner, idp, monkeypatch):
    monkeypatch.setattr(get_settings(), "oidc_auto_create", True)
    assert _sign_in(client, idp, sub="new-9", email="new@example.com").headers["location"] == "/app"
    me = client.get("/api/v1/auth/me", headers={"X-Requested-With": "nexus"}).json()
    assert me["role"] == "member" and me["email"] == "new@example.com"
    client.cookies.clear()
    uid = me["id"]
    client.patch(f"/api/v1/users/{uid}", json={"status": "disabled"}, headers=bearer(owner["access_token"]))
    assert _sign_in(client, idp, sub="new-9", email="new@example.com").headers["location"] == "/login?sso_error=account_disabled"


def test_password_sign_in_still_works_and_sso_off_by_default(client, owner, monkeypatch):
    assert client.get("/api/v1/auth/providers").json()["oidc"]["enabled"] is False
    assert client.get("/api/v1/auth/oidc/login", follow_redirects=False).headers["location"] == "/login?sso_error=not_configured"
    r = client.post("/api/v1/auth/login", json={"email": "owner@example.com", "password": STRONG_PW},
                    headers={"X-Requested-With": "nexus"})
    assert r.status_code == 200
