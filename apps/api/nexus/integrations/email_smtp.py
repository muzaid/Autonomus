"""Email over SMTP. Scope `email.send` unlocks `send_email` (T2, always approval-gated).

The connection test connects, negotiates TLS, signs in and disconnects. It never sends a message.
"""

from __future__ import annotations

import smtplib
import ssl
from typing import Any, Literal

from pydantic import BaseModel, EmailStr, Field

from nexus.core.config import get_settings
from nexus.integrations.base import Connector, Resolved, Scope, SecretField, TestResult


class SMTPConfig(BaseModel):
    host: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9.-]+$", title="SMTP server",
                      description="Host name, e.g. smtp.example.com")
    port: int = Field(default=587, ge=1, le=65535, title="Port")
    security: Literal["starttls", "ssl", "none"] = Field(
        default="starttls", title="Encryption",
        description="starttls (usually port 587), ssl (usually 465) or none (local test servers only)")
    username: str | None = Field(default=None, max_length=255, title="User name",
                                 description="Leave empty if the server doesn't need you to sign in")
    from_address: EmailStr = Field(title="From address")


def smtp_client(host: str, port: int, timeout: float, *, use_ssl: bool = False) -> smtplib.SMTP:
    """Indirection point so tests can substitute a recording SMTP server."""
    if use_ssl:
        return smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
    return smtplib.SMTP(host, port, timeout=timeout)


def open_session(config: dict[str, Any], secrets: dict[str, Any]) -> smtplib.SMTP:
    cfg = SMTPConfig.model_validate(config)
    smtp = smtp_client(cfg.host, cfg.port, 20.0, use_ssl=cfg.security == "ssl")
    try:
        if cfg.security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if cfg.username:
            smtp.login(cfg.username, secrets.get("password") or "")
    except Exception:
        smtp.close()
        raise
    return smtp


def test(config: dict[str, Any], secrets: dict[str, Any]) -> TestResult:
    cfg = SMTPConfig.model_validate(config)
    try:
        smtp = open_session(config, secrets)
        try:
            code, _ = smtp.noop()
        finally:
            try:
                smtp.quit()
            except smtplib.SMTPException:
                smtp.close()
    except smtplib.SMTPAuthenticationError:
        return TestResult(False, "The server rejected the user name or password")
    except smtplib.SMTPNotSupportedError:
        return TestResult(False, "The server doesn't support STARTTLS; choose another encryption setting")
    except (smtplib.SMTPException, OSError) as exc:
        return TestResult(False, f"Could not connect to {cfg.host}:{cfg.port} ({type(exc).__name__})")
    if code != 250:
        return TestResult(False, f"The server answered {code} to a no-op command")
    signed = f" as {cfg.username}" if cfg.username else " without signing in"
    return TestResult(True, f"Connected to {cfg.host}:{cfg.port} ({cfg.security}){signed}. No message was sent.")


def from_environment() -> Resolved | None:
    s = get_settings()
    if not (s.smtp_host and s.smtp_from):
        return None
    return Resolved(
        connector="email_smtp", source="environment", scopes=["email.send"],
        config={"host": s.smtp_host, "port": s.smtp_port, "security": "starttls" if s.smtp_starttls else "none",
                "username": s.smtp_username, "from_address": s.smtp_from},
        secrets={"password": s.smtp_password or ""},
    )


CONNECTOR = Connector(
    key="email_smtp",
    name="Email (SMTP)",
    category="email",
    description="Send email through your own mail server. Every message needs a human approval first.",
    config_model=SMTPConfig,
    secret_fields=(SecretField("password", "Password", required=False,
                               help="Use an app password if your provider offers one"),),
    scopes=(Scope("email.send", "Send email", "T2", "Agents may ask to send email; each message needs approval"),),
    test=test,
    test_note="Connects, starts TLS if chosen and signs in if a user name is set. No message is sent.",
    setup_steps=("Ask your mail provider for its SMTP server, port and encryption.",
                 "Create an app password for NEXUS if your provider supports it.",
                 "Enter the details, save, then test the connection."),
    from_environment=from_environment,
    tools=("send_email",),
)
