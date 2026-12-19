"""send_email (T2): sends a plain-text email through the configured SMTP server.

Never simulated: when SMTP is not configured the tool reports that and nothing is sent.
The Message-ID is derived from the idempotency key so retries can be de-duplicated downstream.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from pydantic import BaseModel, EmailStr, Field

from nexus.core.config import get_settings
from nexus.tools.base import ToolContext, ToolNotConfigured


class SendEmailInput(BaseModel):
    to: list[EmailStr] = Field(min_length=1, max_length=10)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=50_000)


class SendEmailOutput(BaseModel):
    message_id: str
    accepted: list[str]


def configured() -> bool:
    s = get_settings()
    return bool(s.smtp_host and s.smtp_from)


def smtp_client(host: str, port: int, timeout: float) -> smtplib.SMTP:
    """Indirection point so tests can substitute a recording SMTP server."""
    return smtplib.SMTP(host, port, timeout=timeout)


def handle(ctx: ToolContext, args: SendEmailInput) -> SendEmailOutput:
    s = get_settings()
    if not configured():
        raise ToolNotConfigured("Email is not configured (set NEXUS_SMTP_HOST and NEXUS_SMTP_FROM). Nothing was sent.")
    msg = EmailMessage()
    msg["From"] = s.smtp_from
    msg["To"] = ", ".join(args.to)
    msg["Subject"] = args.subject
    domain = s.smtp_from.split("@")[-1]
    msg["Message-ID"] = f"<{ctx.idempotency_key[:48]}@{domain}>"
    msg.set_content(args.body)
    with smtp_client(s.smtp_host, s.smtp_port, 20.0) as smtp:
        if s.smtp_starttls:
            smtp.starttls()
        if s.smtp_username:
            smtp.login(s.smtp_username, s.smtp_password or "")
        refused = smtp.send_message(msg) or {}
    return SendEmailOutput(message_id=msg["Message-ID"], accepted=[a for a in args.to if a not in refused])
