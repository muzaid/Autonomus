from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func, select

from nexus.api.deps import DB, require, limit
from nexus.models import Conversation, Message
from nexus.schemas.common import Page
from nexus.schemas.work import ConversationCreate, ConversationOut, ConversationUpdate, MessageCreate, MessageOut
from nexus.services import chat
from nexus.services.auth import Principal

router = APIRouter(prefix="/conversations", tags=["conversations"])
Chat = Annotated[Principal, Depends(require("chat:use"))]


def _conv(db, p: Principal, cid: uuid.UUID) -> Conversation:
    return chat.get_conversation(db, workspace_id=p.workspace_id, user_id=p.user_id, conversation_id=cid)


@router.get("", response_model=Page[ConversationOut])
def list_conversations(
    db: DB, p: Chat, limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0
) -> Page[ConversationOut]:
    q = select(Conversation).where(Conversation.workspace_id == p.workspace_id, Conversation.user_id == p.user_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(Conversation.updated_at.desc()).limit(limit).offset(offset))
    return Page(items=[ConversationOut.model_validate(c) for c in rows], total=total, limit=limit, offset=offset)


@router.post("", response_model=ConversationOut, status_code=201)
def create_conversation(body: ConversationCreate, db: DB, p: Chat) -> ConversationOut:
    c = Conversation(workspace_id=p.workspace_id, user_id=p.user_id, title=body.title, channel="text")
    db.add(c)
    db.flush()
    return ConversationOut.model_validate(c)


@router.patch("/{cid}", response_model=ConversationOut)
def rename(cid: uuid.UUID, body: ConversationUpdate, db: DB, p: Chat) -> ConversationOut:
    c = _conv(db, p, cid)
    c.title = body.title
    db.flush()
    return ConversationOut.model_validate(c)


@router.delete("/{cid}", status_code=204)
def delete_conversation(cid: uuid.UUID, db: DB, p: Chat) -> Response:
    db.delete(_conv(db, p, cid))
    return Response(status_code=204)


@router.get("/{cid}/messages", response_model=list[MessageOut])
def list_messages(cid: uuid.UUID, db: DB, p: Chat) -> list[MessageOut]:
    c = _conv(db, p, cid)
    rows = db.scalars(select(Message).where(Message.conversation_id == c.id).order_by(Message.created_at))
    return [MessageOut.model_validate(m) for m in rows]


@router.post("/{cid}/messages", response_model=list[MessageOut], status_code=201, dependencies=[Depends(limit("chat", 30))],
             summary="Send a message and wait for the full reply (use the chat WebSocket for streaming)")
def send_message(cid: uuid.UUID, body: MessageCreate, db: DB, p: Chat) -> list[MessageOut]:
    c = _conv(db, p, cid)
    user_msg = chat.add_user_message(db, c, body.content)
    db.commit()  # the user's message is kept even if the model call fails
    assistant = chat.reply(db, c)
    return [MessageOut.model_validate(user_msg), MessageOut.model_validate(assistant)]
