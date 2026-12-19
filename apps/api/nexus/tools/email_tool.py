"""send_email (T2): sends a plain-text email through the workspace's Email (SMTP) integration, or the
server's NEXUS_SMTP_* settings when the workspace hasn't set one up.

Never simulated: when email isn't set up the policy engine denies the call and nothing is sent.
The Message-ID is derived from the idempotency key so retries can be de-duplicated downstream.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from pydantic import BaseModel, EmailStr, Field

from nexus.integrations import email_smtp
from nexus.integrations.base import IntegrationAuthFailed
from nexus.tools.base import ToolContext, ToolNotConfigured


class SendEmailInput(BaseModel):
    to: list[EmailStr] = Field(min_length=1, max_length=10)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=50_000)


class SendEmailOutput(BaseModel):
    message_id: str
    accepted: list[str]


def handle(ctx: ToolContext, args: SendEmailInput) -> SendEmailOutput:
    if ctx.integration is None:
        raise ToolNotConfigured("Email is not set up (Integrations → Email, or NEXUS_SMTP_*). Nothing was sent.")
    cfg = email_smtp.SMTPConfig.model_validate(ctx.integration.config)
    msg = EmailMessage()
    msg["From"] = cfg.from_address
    msg["To"] = ", ".join(args.to)
    msg["Subject"] = args.subject
    domain = cfg.from_address.split("@")[-1]
    msg["Message-ID"] = f"<{ctx.idempotency_key[:48]}@{domain}>"
    msg.set_content(args.body)
    try:
        smtp = email_smtp.open_session(ctx.integration.config, ctx.integration.secrets)
    except smtplib.SMTPAuthenticationError as exc:
        raise IntegrationAuthFailed("The mail server rejected the saved user name or password. Nothing was sent.") from exc
    try:
        refused = smtp.send_message(msg) or {}
    finally:
        try:
            smtp.quit()
        except (smtplib.SMTPException, OSError):  # already handed over; a failed QUIT changes nothing
            smtp.close()
    return SendEmailOutput(message_id=msg["Message-ID"], accepted=[a for a in args.to if a not in refused])
