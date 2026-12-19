"""Connector contract.

A connector declares what an administrator must enter (non-secret settings and secret credentials),
the scopes it can grant and which tools each scope unlocks, how to test the connection, and an
optional check of a tool call's arguments against its settings (e.g. a repository allowlist).

Connectors never decide whether a call is allowed: the policy engine does, using `service.tool_problem`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from nexus.core.config import get_settings
from nexus.tools.base import ToolError

Category = Literal["email", "web_research", "developer", "messaging", "calendar", "file_storage",
                   "project_management", "business"]


class IntegrationAuthFailed(ToolError):
    """The external service rejected the saved credentials. The integration is marked as `error`."""


@dataclass(frozen=True)
class SecretField:
    key: str
    label: str
    required: bool = True
    help: str = ""


@dataclass(frozen=True)
class Scope:
    key: str
    label: str
    risk_tier: str
    description: str


@dataclass
class TestResult:
    ok: bool
    detail: str


@dataclass
class Resolved:
    """Credentials and settings for one call. Built by the gateway; handlers never touch the DB."""

    connector: str
    config: dict[str, Any]
    secrets: dict[str, Any]
    scopes: list[str]
    source: Literal["workspace", "environment"] = "workspace"
    integration_id: str | None = None


@dataclass(frozen=True)
class Connector:
    key: str
    name: str
    category: Category
    description: str
    config_model: type[BaseModel] | None
    secret_fields: tuple[SecretField, ...]
    scopes: tuple[Scope, ...]
    test: Callable[[dict[str, Any], dict[str, Any]], TestResult] | None
    test_note: str = ""
    setup_steps: tuple[str, ...] = ()
    docs_url: str | None = None
    # Not set up-able in this build (e.g. needs an OAuth app registration). Shown, honestly labelled.
    unavailable_reason: str | None = None
    # Extra policy check of a tool call against the saved settings; returns a reason to deny, or None.
    check_args: Callable[[dict[str, Any], str, dict[str, Any]], str | None] | None = None
    # Cross-field validation of settings + credentials before saving; returns a problem, or None.
    validate: Callable[[dict[str, Any], dict[str, Any]], str | None] | None = None
    # Server-environment fallback (ops-managed), used only when the workspace hasn't set it up.
    from_environment: Callable[[], Resolved | None] | None = None
    tools: tuple[str, ...] = field(default_factory=tuple)

    @property
    def available(self) -> bool:
        return self.unavailable_reason is None

    def scope(self, key: str) -> Scope | None:
        return next((s for s in self.scopes if s.key == key), None)

    def describe(self) -> dict[str, Any]:
        schema = self.config_model.model_json_schema() if self.config_model else {"properties": {}, "required": []}
        return {
            "key": self.key,
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "available": self.available,
            "unavailable_reason": self.unavailable_reason,
            "config_schema": schema,
            "secret_fields": [vars(f) for f in self.secret_fields],
            "scopes": [vars(s) for s in self.scopes],
            "test_note": self.test_note,
            "setup_steps": list(self.setup_steps),
            "docs_url": self.docs_url,
        }


# ---------------------------------------------------------------- outbound HTTP

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def check_base_url(url: str) -> str:
    """Administrator-supplied service URL: https, or http only for a server on this machine."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http(s) URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("must not contain credentials, a query or a fragment")
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise ValueError("must use https (plain http is allowed only for localhost)")
    return url.rstrip("/")


def _default_client(**kwargs: Any) -> httpx.Client:
    return httpx.Client(**kwargs)


client_factory: Callable[..., httpx.Client] = _default_client


def http_client() -> httpx.Client:
    """All connector HTTP goes through here (tests substitute a mock transport). No redirects are
    followed, so credentials are never forwarded to a host the administrator didn't configure."""
    return client_factory(timeout=get_settings().integration_http_timeout_seconds, follow_redirects=False,
                          headers={"User-Agent": "NEXUS-AI-integrations/1"})


def http_error(service: str, resp: httpx.Response) -> ToolError:
    if resp.status_code in (401, 403):
        return IntegrationAuthFailed(f"{service} rejected the saved credentials (HTTP {resp.status_code})")
    if resp.status_code == 429:
        err = ToolError(f"{service} rate limit reached (HTTP 429); try again later")
        err.retryable = True
        return err
    text = resp.text[:200].replace("\n", " ")
    return ToolError(f"{service} returned HTTP {resp.status_code}: {text}")


def request(service: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
    try:
        with http_client() as c:
            resp = c.request(method, url, **kwargs)
    except httpx.TimeoutException as exc:
        raise ToolError(f"{service} did not respond in time") from exc
    except httpx.HTTPError as exc:
        raise ToolError(f"Could not reach {service}: {type(exc).__name__}") from exc
    if resp.status_code >= 300:
        raise http_error(service, resp)
    return resp
