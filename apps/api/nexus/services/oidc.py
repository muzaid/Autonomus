"""Sign-in with an external identity provider (OpenID Connect, Authorization Code flow + PKCE).

1. /auth/oidc/login creates `state`, `nonce` and a PKCE verifier, keeps them in a short-lived signed,
   httpOnly cookie, and redirects to the provider.
2. /auth/oidc/callback checks `state` against the cookie, exchanges the code (with the verifier) at
   the token endpoint, and validates the ID token: signature with the provider's published keys
   (asymmetric algorithms only), issuer, audience, expiry and nonce.
3. The person is matched by issuer + subject. The first time, an existing account can be linked by
   email, but only for a verified email (and an allowed domain when a list is set), and only if that
   account isn't linked to another identity. Unknown people are refused unless auto-create is on.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.core.config import get_settings
from nexus.db.base import utcnow
from nexus.models import User, Workspace
from nexus.services import audit
from nexus.services.auth import IssuedTokens, _issue
from nexus.services.rbac import get_system_role

STATE_TTL_SECONDS = 600
ALLOWED_ALGS = {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
CACHE_SECONDS = 3600


class OIDCError(Exception):
    """Sign-in refused. `code` goes to the login page; `detail` only to the audit log."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


def _default_client(**kwargs: Any) -> httpx.Client:
    return httpx.Client(**kwargs)


client_factory: Callable[..., httpx.Client] = _default_client  # tests substitute a simulated provider
_cache: dict[str, tuple[float, Any]] = {}


def enabled() -> bool:
    s = get_settings()
    return bool(s.oidc_issuer and s.oidc_client_id and s.oidc_redirect_uri)


def _get_json(url: str) -> dict[str, Any]:
    try:
        with client_factory(timeout=10.0, follow_redirects=False) as c:
            r = c.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OIDCError("provider_unreachable", f"GET {url}: {type(exc).__name__}") from exc
    if r.status_code != 200:
        raise OIDCError("provider_error", f"GET {url}: HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError as exc:
        raise OIDCError("provider_error", f"GET {url}: not JSON") from exc


def _cached(key: str, fetch: Callable[[], Any], *, force: bool = False) -> Any:
    hit = _cache.get(key)
    if hit and not force and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    value = fetch()
    _cache[key] = (time.monotonic(), value)
    return value


def discovery() -> dict[str, Any]:
    issuer = (get_settings().oidc_issuer or "").rstrip("/")
    doc = _cached(f"disc:{issuer}", lambda: _get_json(f"{issuer}/.well-known/openid-configuration"))
    if doc.get("issuer", "").rstrip("/") != issuer:
        raise OIDCError("provider_error", "discovery document issuer does not match NEXUS_OIDC_ISSUER")
    for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not str(doc.get(k, "")).startswith("https://") and not str(doc.get(k, "")).startswith("http://localhost"):
            raise OIDCError("provider_error", f"discovery document has no usable {k}")
    return doc


def _sign_state(payload: dict[str, Any]) -> str:
    s = get_settings()
    return jwt.encode({**payload, "typ": "oidc_state", "exp": int(time.time()) + STATE_TTL_SECONDS},
                      s.jwt_secret, algorithm=s.jwt_algorithm)


def _read_state(cookie: str | None) -> dict[str, Any]:
    s = get_settings()
    if not cookie:
        raise OIDCError("state_missing", "no sign-in state cookie (expired, or the flow started in another browser)")
    try:
        data = jwt.decode(cookie, s.jwt_secret, algorithms=[s.jwt_algorithm], options={"require": ["exp"]})
    except jwt.PyJWTError as exc:
        raise OIDCError("state_invalid", f"state cookie rejected: {type(exc).__name__}") from exc
    if data.get("typ") != "oidc_state":
        raise OIDCError("state_invalid", "wrong cookie type")
    return data


def start() -> tuple[str, str]:
    """(provider URL to redirect to, signed state cookie value)."""
    s = get_settings()
    doc = discovery()
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {"response_type": "code", "client_id": s.oidc_client_id, "redirect_uri": s.oidc_redirect_uri,
              "scope": s.oidc_scopes, "state": state, "nonce": nonce, "code_challenge": challenge,
              "code_challenge_method": "S256"}
    sep = "&" if "?" in doc["authorization_endpoint"] else "?"
    return f"{doc['authorization_endpoint']}{sep}{urlencode(params)}", _sign_state(
        {"state": state, "nonce": nonce, "verifier": verifier})


def _signing_key(token: str, doc: dict[str, Any]) -> Any:
    kid = jwt.get_unverified_header(token).get("kid")
    for force in (False, True):  # refetch once: the provider may have rotated its keys
        jwks = _cached(f"jwks:{doc['jwks_uri']}", lambda: _get_json(doc["jwks_uri"]), force=force)
        for k in jwks.get("keys", []):
            if kid is None or k.get("kid") == kid:
                try:
                    return jwt.PyJWK.from_dict(k)
                except jwt.PyJWTError:
                    continue
    raise OIDCError("token_invalid", f"no published key matches kid={kid!r}")


def _exchange(code: str, verifier: str, doc: dict[str, Any]) -> dict[str, Any]:
    s = get_settings()
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": s.oidc_redirect_uri,
            "client_id": s.oidc_client_id, "code_verifier": verifier}
    auth = (s.oidc_client_id, s.oidc_client_secret) if s.oidc_client_secret else None
    try:
        with client_factory(timeout=10.0, follow_redirects=False) as c:
            r = c.post(doc["token_endpoint"], data=form, auth=auth, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OIDCError("provider_unreachable", f"token endpoint: {type(exc).__name__}") from exc
    if r.status_code != 200:
        raise OIDCError("code_rejected", f"token endpoint: HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError as exc:
        raise OIDCError("provider_error", "token endpoint answered with something that isn't JSON") from exc


def validate_id_token(token: str, *, nonce: str) -> dict[str, Any]:
    s = get_settings()
    doc = discovery()
    try:
        alg = jwt.get_unverified_header(token).get("alg")
    except jwt.PyJWTError as exc:
        raise OIDCError("token_invalid", "ID token is not a JWT") from exc
    offered = set(doc.get("id_token_signing_alg_values_supported") or ["RS256"])
    if alg not in ALLOWED_ALGS or alg not in offered:
        raise OIDCError("token_invalid", f"ID token algorithm {alg!r} is not accepted")
    key = _signing_key(token, doc)
    try:
        claims = jwt.decode(token, key=key, algorithms=[alg], audience=s.oidc_client_id, issuer=doc["issuer"],
                            leeway=60, options={"require": ["exp", "iat", "sub", "iss", "aud"]})
    except jwt.PyJWTError as exc:
        raise OIDCError("token_invalid", f"ID token rejected: {type(exc).__name__}: {exc}") from exc
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise OIDCError("token_invalid", "ID token nonce does not match this sign-in")
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != s.oidc_client_id:
        raise OIDCError("token_invalid", "ID token was issued to another client (azp)")
    return claims


def _match_user(db: Session, claims: dict[str, Any]) -> User:
    s = get_settings()
    subject = f"{claims['iss']}|{claims['sub']}"[:400]
    user = db.scalar(select(User).where(User.identity_subject == subject))
    email = str(claims.get("email") or "").lower()
    verified = claims.get("email_verified") is True
    domain_ok = not s.oidc_allowed_domains or email.rsplit("@", 1)[-1] in {d.lower() for d in s.oidc_allowed_domains}
    if user is None:
        if not (email and verified):
            raise OIDCError("email_unverified", "the provider did not supply a verified email for a first sign-in")
        if not domain_ok:
            raise OIDCError("domain_not_allowed", f"email domain of {email!r} is not in NEXUS_OIDC_ALLOWED_DOMAINS")
        user = db.scalar(select(User).where(User.email == email))
        if user is not None:
            if user.identity_subject and user.identity_subject != subject:
                raise OIDCError("identity_conflict", "this account is linked to a different identity")
            user.identity_subject = subject  # first sign-in links the existing account
            audit.record(db, action="auth.oidc_linked", outcome="success", actor_type="user", actor_id=user.id,
                         workspace_id=user.workspace_id, details={"issuer": claims["iss"]})
        elif s.oidc_auto_create:
            workspaces = list(db.scalars(select(Workspace).limit(2)))
            if len(workspaces) != 1:
                raise OIDCError("no_account", "auto-create needs exactly one workspace")
            user = User(workspace_id=workspaces[0].id, email=email,
                        display_name=str(claims.get("name") or email.split("@")[0])[:200], password_hash=None,
                        identity_subject=subject, role_id=get_system_role(db, "member").id, status="active")
            db.add(user)
            db.flush()
            db.refresh(user)
            audit.record(db, action="user.create", outcome="success", actor_type="system", actor_id="oidc",
                         workspace_id=user.workspace_id, resource_type="user", resource_id=user.id,
                         details={"via": "oidc", "role": "member"})
        else:
            raise OIDCError("no_account", f"no NEXUS account for {email!r} (ask an owner to add you)")
    elif s.oidc_allowed_domains and not domain_ok and email:
        raise OIDCError("domain_not_allowed", f"email domain of {email!r} is no longer allowed")
    if user.status != "active":
        raise OIDCError("account_disabled", "the NEXUS account is disabled")
    return user


def finish(db: Session, *, code: str | None, state: str | None, cookie: str | None, error: str | None,
           ip: str | None, user_agent: str | None) -> IssuedTokens:
    if error:
        raise OIDCError("provider_denied", f"provider returned error={error[:100]}")
    data = _read_state(cookie)
    if not state or not secrets.compare_digest(state, str(data.get("state", ""))):
        raise OIDCError("state_mismatch", "state parameter does not match this browser's sign-in")
    if not code:
        raise OIDCError("code_missing", "no authorization code")
    tokens = _exchange(code, data["verifier"], discovery())
    if not tokens.get("id_token"):
        raise OIDCError("token_invalid", "token response has no ID token")
    claims = validate_id_token(str(tokens["id_token"]), nonce=str(data["nonce"]))
    user = _match_user(db, claims)
    user.last_login_at = utcnow()
    issued = _issue(db, user, ip=ip, user_agent=user_agent)
    audit.record(db, action="auth.login", outcome="success", actor_type="user", actor_id=user.id,
                 workspace_id=user.workspace_id, resource_type="session", resource_id=issued.session.id, ip=ip,
                 details={"method": "oidc", "issuer": claims["iss"]})
    return issued
