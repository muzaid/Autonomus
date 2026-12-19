"""Persistent conversations with the orchestrator persona (streaming and non-streaming)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from nexus.agents.orchestrator import CHAT_SYSTEM_SUFFIX
from nexus.agents.registry import get_spec, sync_agents
from nexus.ai.providers import LLMMessage, LLMRequest, LLMResult, StreamChunk, get_provider
from nexus.core.errors import NotFound
from nexus.models import Conversation, Message

HISTORY_LIMIT = 40


def get_conversation(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID) -> Conversation:
    conv = db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.workspace_id == workspace_id,
            Conversation.user_id == user_id,  # conversations are private to their owner
        )
    )
    if conv is None:
        raise NotFound("Conversation not found")
    return conv


def _history(db: Session, conv: Conversation) -> list[LLMMessage]:
    rows = list(
        db.scalars(
            select(Message)
            .where(Message.conversation_id == conv.id, Message.role.in_(("user", "assistant")))
            .order_by(Message.created_at.desc())
            .limit(HISTORY_LIMIT)
        )
    )[::-1]
    msgs = [LLMMessage(role=m.role, content=m.content) for m in rows]  # type: ignore[arg-type]
    while msgs and msgs[0].role != "user":  # API requires the first message to be from the user
        msgs.pop(0)
    return msgs


def _request(db: Session, conv: Conversation) -> tuple[LLMRequest, str | None]:
    spec = get_spec("orchestrator")
    agent = sync_agents(db, conv.workspace_id)["orchestrator"]
    cfg = {**spec.default_model_config(), **(agent.model_config_ or {})}
    req = LLMRequest(
        system=f"{spec.system_prompt()}\n\n{CHAT_SYSTEM_SUFFIX}",
        messages=_history(db, conv),
        max_tokens=int(cfg.get("max_tokens") or 16000),
        effort="medium",
        model=cfg.get("model"),
    )
    return req, cfg.get("provider")


def add_user_message(db: Session, conv: Conversation, content: str) -> Message:
    msg = Message(conversation_id=conv.id, role="user", content=content, meta={})
    db.add(msg)
    if conv.title == "New conversation":
        conv.title = content.strip().splitlines()[0][:80] or conv.title
    db.flush()
    return msg


def save_assistant(db: Session, conv: Conversation, result: LLMResult) -> Message:
    msg = Message(
        conversation_id=conv.id, role="assistant", content=result.text, agent_name="orchestrator",
        meta={"provider": result.provider, "model": result.model, "input_tokens": result.input_tokens,
              "output_tokens": result.output_tokens},
    )
    db.add(msg)
    db.flush()
    return msg


def reply(db: Session, conv: Conversation) -> Message:
    req, provider = _request(db, conv)
    db.commit()
    result = get_provider(provider).generate(req)
    return save_assistant(db, conv, result)


def stream_reply(db: Session, conv: Conversation) -> Iterator[StreamChunk]:
    req, provider = _request(db, conv)
    db.commit()
    yield from get_provider(provider).stream(req)
