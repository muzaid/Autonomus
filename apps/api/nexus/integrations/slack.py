"""Slack through an incoming webhook (posts to one channel). Scope `messages.post` unlocks
`slack_post_message` (T2, approval-gated).

A webhook can't be checked without posting, so the connection test posts one short, clearly
labelled test message, and the setup screen says so before the administrator runs it.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from nexus.integrations.base import Connector, Scope, SecretField, TestResult, request
from nexus.tools.base import ToolContext, ToolError, ToolNotConfigured

WEBHOOK = re.compile(r"^https://hooks\.slack\.com/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9]+$")


class SlackConfig(BaseModel):
    channel_label: str = Field(min_length=1, max_length=80, title="Channel",
                               description="The channel this webhook posts to, e.g. #ops (shown to reviewers)")


def validate(config: dict[str, Any], secrets: dict[str, Any]) -> str | None:
    if not WEBHOOK.match(str(secrets.get("webhook_url", ""))):
        return "The webhook URL must look like https://hooks.slack.com/services/…"
    return None


def post(secrets: dict[str, Any], text: str) -> None:
    url = str(secrets.get("webhook_url", ""))
    if not WEBHOOK.match(url):
        raise ToolError("The saved Slack webhook URL is not valid")
    resp = request("Slack", "POST", url, json={"text": text})
    if resp.text.strip() != "ok":
        raise ToolError(f"Slack did not accept the message: {resp.text[:120]}")


def test(config: dict[str, Any], secrets: dict[str, Any]) -> TestResult:
    problem = validate(config, secrets)
    if problem:
        return TestResult(False, problem)
    try:
        post(secrets, "NEXUS connection test: this webhook is connected. No action is needed.")
    except ToolError as exc:
        return TestResult(False, str(exc))
    return TestResult(True, f"Posted a test message to {config.get('channel_label')}")


class SlackPostInput(BaseModel):
    text: str = Field(min_length=1, max_length=4000, description="The message to post (Slack mrkdwn)")


class SlackPostOutput(BaseModel):
    channel: str
    posted: bool


def handle(ctx: ToolContext, args: SlackPostInput) -> SlackPostOutput:
    if ctx.integration is None:
        raise ToolNotConfigured("Slack is not set up in this workspace. Nothing was posted.")
    post(ctx.integration.secrets, args.text)
    return SlackPostOutput(channel=str(ctx.integration.config.get("channel_label", "")), posted=True)


CONNECTOR = Connector(
    key="slack",
    name="Slack",
    category="messaging",
    description="Post messages to one Slack channel through an incoming webhook. Each post needs approval.",
    config_model=SlackConfig,
    secret_fields=(SecretField("webhook_url", "Webhook URL", help="https://hooks.slack.com/services/…"),),
    scopes=(Scope("messages.post", "Post messages", "T2", "Agents may ask to post; each message needs approval"),),
    test=test,
    validate=validate,
    test_note="Posts one short test message to the channel. Slack webhooks can't be checked any other way.",
    setup_steps=("In Slack, create an app, turn on Incoming Webhooks and add one for the channel.",
                 "Paste the webhook URL and the channel name, save, then test (this posts a test message)."),
    docs_url="https://api.slack.com/messaging/webhooks",
    tools=("slack_post_message",),
)
