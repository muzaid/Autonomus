from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from nexus.api.deps import ACCESS_COOKIE, DB, REFRESH_COOKIE, CurrentPrincipal, check_csrf, client_ip
from nexus.api.serializers import me_out
from nexus.core.config import get_settings
from nexus.core.errors import Unauthorized
from nexus.core.ratelimit import get_rate_limiter
from nexus.models import User
from nexus.schemas.identity import BootstrapRequest, LoginRequest, MeOut, TokenOut
from nexus.services import audit
from nexus.services import auth as auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_cookies(response: Response, access: str, refresh: str) -> None:
    s = get_settings()
    response.set_cookie(
        ACCESS_COOKIE, access, httponly=True, secure=s.cookie_secure, samesite="strict",
        max_age=s.access_token_ttl_minutes * 60, path="/",
    )
    response.set_cookie(
        REFRESH_COOKIE, refresh, httponly=True, secure=s.cookie_secure, samesite="strict",
        max_age=s.refresh_token_ttl_days * 86400, path="/api/v1/auth",
    )


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/api/v1/auth")


def _token_out(db, issued: auth_service.IssuedTokens) -> TokenOut:
    return TokenOut(
        access_token=issued.access_token,
        expires_in=get_settings().access_token_ttl_minutes * 60,
        user=me_out(issued.user),
    )


def _limit(request: Request, bucket: str) -> None:
    s = get_settings()
    get_rate_limiter().hit(
        f"{bucket}:{client_ip(request)}", limit=s.login_rate_limit, window_seconds=s.login_rate_window_seconds
    )


@router.get("/status", summary="Whether first-run bootstrap is still required")
def auth_status(db: DB) -> dict:
    initialised = db.scalar(select(func.count()).select_from(User)) > 0
    return {"initialised": initialised, "bootstrap_token_required": bool(get_settings().bootstrap_token)}


@router.post("/bootstrap", response_model=TokenOut, status_code=201, summary="Create the first workspace and owner")
def bootstrap(body: BootstrapRequest, request: Request, response: Response, db: DB) -> TokenOut:
    check_csrf(request)
    _limit(request, "bootstrap")
    issued = auth_service.bootstrap(
        db, workspace_name=body.workspace_name, email=body.email, display_name=body.display_name,
        password=body.password, token=body.bootstrap_token, ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_cookies(response, issued.access_token, issued.refresh_token)
    return _token_out(db, issued)


@router.post("/login", response_model=TokenOut)
def login(body: LoginRequest, request: Request, response: Response, db: DB) -> TokenOut:
    check_csrf(request)
    _limit(request, "login")
    issued = auth_service.login(
        db, email=body.email, password=body.password, ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_cookies(response, issued.access_token, issued.refresh_token)
    return _token_out(db, issued)


@router.post("/refresh", response_model=TokenOut, summary="Rotate the refresh token and issue a new access token")
def refresh(request: Request, response: Response, db: DB) -> TokenOut:
    check_csrf(request)
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise Unauthorized("No refresh token")
    issued = auth_service.refresh(
        db, refresh_token=token, ip=client_ip(request), user_agent=request.headers.get("user-agent")
    )
    _set_cookies(response, issued.access_token, issued.refresh_token)
    return _token_out(db, issued)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, principal: CurrentPrincipal, db: DB) -> Response:
    auth_service.revoke_session(db, principal.session_id)
    audit.record(
        db, action="auth.logout", outcome="success", actor_type="user", actor_id=principal.user_id,
        workspace_id=principal.workspace_id, resource_type="session", resource_id=principal.session_id,
        ip=client_ip(request),
    )
    response.status_code = 204
    _clear_cookies(response)
    return response


@router.get("/me", response_model=MeOut)
def me(principal: CurrentPrincipal, db: DB) -> MeOut:
    return me_out(db.get(User, principal.user_id))


# ----------------------------------------------------------------- single sign-on (OIDC)

OIDC_COOKIE = "nexus_oidc"
OIDC_COOKIE_PATH = "/api/v1/auth/oidc"


@router.get("/providers", summary="Which sign-in methods this server offers")
def providers() -> dict:
    from nexus.services import oidc

    s = get_settings()
    return {"password": True, "oidc": {"enabled": oidc.enabled(), "name": s.oidc_provider_name}}


def _login_redirect(code: str) -> RedirectResponse:
    r = RedirectResponse(f"/login?sso_error={code}", status_code=303)
    r.delete_cookie(OIDC_COOKIE, path=OIDC_COOKIE_PATH)
    return r


@router.get("/oidc/login", summary="Start single sign-on (redirects to the identity provider)")
def oidc_login(request: Request) -> RedirectResponse:
    from nexus.services import oidc

    if not oidc.enabled():
        return _login_redirect("not_configured")
    _limit(request, "oidc")
    try:
        url, state_cookie = oidc.start()
    except oidc.OIDCError as exc:
        audit.record_independent(action="auth.oidc", outcome="failure", actor_type="anonymous", ip=client_ip(request),
                                 details={"code": exc.code, "detail": exc.detail[:300]})
        return _login_redirect(exc.code)
    r = RedirectResponse(url, status_code=303)
    # Lax, not Strict: the browser must send it on the provider's top-level redirect back to us.
    r.set_cookie(OIDC_COOKIE, state_cookie, httponly=True, secure=get_settings().cookie_secure, samesite="lax",
                 max_age=600, path=OIDC_COOKIE_PATH)
    return r


@router.get("/oidc/callback", summary="Identity provider redirects back here")
def oidc_callback(request: Request, db: DB, code: str | None = None, state: str | None = None,
                  error: str | None = None) -> RedirectResponse:
    from nexus.services import oidc

    if not oidc.enabled():
        return _login_redirect("not_configured")
    _limit(request, "oidc")
    try:
        issued = oidc.finish(db, code=code, state=state, cookie=request.cookies.get(OIDC_COOKIE), error=error,
                             ip=client_ip(request), user_agent=request.headers.get("user-agent"))
    except oidc.OIDCError as exc:
        db.rollback()
        audit.record_independent(action="auth.login", outcome="failure", actor_type="anonymous", ip=client_ip(request),
                                 details={"method": "oidc", "code": exc.code, "detail": exc.detail[:300]})
        return _login_redirect(exc.code)
    path = get_settings().oidc_post_login_path
    r = RedirectResponse(path if path.startswith("/") and not path.startswith("//") else "/app", status_code=303)
    _set_cookies(r, issued.access_token, issued.refresh_token)
    r.delete_cookie(OIDC_COOKIE, path=OIDC_COOKIE_PATH)
    return r
