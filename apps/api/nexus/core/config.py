"""Environment-driven configuration. No secrets are hardcoded here."""

from __future__ import annotations

import logging
import secrets
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("nexus.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="NEXUS_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    app_name: str = "NEXUS AI"
    log_level: str = "INFO"

    database_url: str = "sqlite:///./nexus.db"
    redis_url: str | None = None

    # Auth
    jwt_secret: str | None = None
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 7
    cookie_secure: bool = False
    # Required in production to call POST /auth/bootstrap (first-owner creation).
    bootstrap_token: str | None = None

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    # Single sign-on (OpenID Connect, Authorization Code + PKCE). On when issuer, client ID and redirect
    # URI are set. The redirect URI is the public web address + /api/v1/auth/oidc/callback.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_redirect_uri: str | None = None
    oidc_scopes: str = "openid email profile"
    oidc_provider_name: str = "single sign-on"
    # Email domains allowed to sign in this way (empty = any verified email).
    oidc_allowed_domains: list[str] = Field(default_factory=list)
    # Unknown people are refused unless this is on; then they become members of the (only) workspace.
    oidc_auto_create: bool = False
    oidc_post_login_path: str = "/app"

    # Rate limiting (per client IP + route bucket)
    login_rate_limit: int = 10
    login_rate_window_seconds: int = 60
    # Multiplies the per-user limits on endpoints that start work or call a model (see api.deps.limit).
    user_rate_limit_scale: float = 1.0

    # AI providers (only presence is reported; values never logged or returned)
    # auto = first configured of anthropic, openai_compatible, local
    llm_provider: Literal["auto", "anthropic", "openai_compatible", "local"] = "auto"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str = "gpt-4o-mini"
    local_model_base_url: str | None = None
    local_model: str = "llama3.1"

    # Voice. Browser speech (Web Speech API) needs no configuration; server speech uses the
    # OpenAI-compatible key/base URL above.
    voice_stt_model: str = "whisper-1"
    voice_tts_model: str = "tts-1"
    voice_default: str = "alloy"
    voice_max_audio_bytes: int = 10_000_000

    # Email (send_email tool). Unset = tool reports "not configured" and never pretends to send.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_starttls: bool = True

    # Policy
    policy_version: str = "1"
    approval_ttl_minutes: int = 24 * 60
    step_up_approval_ttl_minutes: int = 60
    max_tool_calls_per_task: int = 8

    # Task engine
    # Run the task worker inside the API process (convenient for development). In production run
    # `python -m nexus.worker` as a separate service and set this to false.
    embedded_worker: bool = True
    worker_poll_seconds: float = 1.0
    task_lease_seconds: int = 300
    max_parallel_tasks: int = 4

    # Local nodes
    # Base64 32-byte Ed25519 seed used to sign node jobs. Unset: derived from NEXUS_JWT_SECRET.
    node_signing_key: str | None = None
    node_pairing_ttl_minutes: int = 15
    node_job_claim_ttl_seconds: int = 600  # a queued job must be claimed within this time
    node_lease_grace_seconds: int = 30  # added to the tool timeout to form the execution lease
    node_offline_after_seconds: int = 90

    # Semantic memory search (off unless a model is set). Any OpenAI-compatible POST {base}/embeddings
    # works (OpenAI, Ollama, vLLM, ...). Base URL and key default to the OpenAI-compatible settings.
    # Memory and document text is sent to this service to be embedded.
    embedding_model: str | None = None
    embedding_base_url: str | None = None
    embedding_api_key: str | None = None
    embedding_batch_size: int = 32
    semantic_search_max_items: int = 3000
    semantic_min_similarity: float = 0.3  # cosine; tune per model (unrelated text scores lower)

    # Monitoring: GET /metrics (Prometheus) is served only when this bearer token is set.
    metrics_token: str | None = None

    # Integrations
    # Fernet keys (urlsafe base64, 32 bytes) that encrypt saved integration credentials, comma-separated:
    # the first encrypts, every key decrypts (for rotation). Unset outside production: derived from
    # NEXUS_JWT_SECRET. Required in production.
    secrets_key: str | None = None
    integration_http_timeout_seconds: float = 15.0

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        if self.environment == "production":
            if not self.jwt_secret or len(self.jwt_secret) < 32:
                raise ValueError("NEXUS_JWT_SECRET must be set (>=32 chars) in production")
            if not self.bootstrap_token:
                raise ValueError("NEXUS_BOOTSTRAP_TOKEN must be set in production")
            if not self.cookie_secure:
                raise ValueError("NEXUS_COOKIE_SECURE must be true in production")
            if self.database_url.startswith("sqlite"):
                raise ValueError("SQLite is not supported in production; use PostgreSQL")
            if not self.secrets_key:
                raise ValueError("NEXUS_SECRETS_KEY must be set in production (encrypts integration credentials)")
        elif not self.jwt_secret:
            # Ephemeral dev secret: sessions are invalidated on restart. Set NEXUS_JWT_SECRET to persist.
            self.jwt_secret = secrets.token_urlsafe(48)
            log.warning("NEXUS_JWT_SECRET not set; using an ephemeral development secret")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
