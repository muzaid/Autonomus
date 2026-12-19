"""WebSocket endpoints: live chat streaming and task/agent event feed.

Browsers cannot attach Authorization headers to WebSockets, so clients first POST /ws/ticket
(normal cookie/bearer auth) to obtain a single-use ticket valid for 60 seconds, then connect
with ?ticket=... . The Origin header is checked against NEXUS_CORS_ORIGINS.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from datetime import timedelta
from typing import Any

import anyio
import jwt
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from nexus.ai.providers import LLMError, LLMResult
from nexus.api.deps import CurrentPrincipal, limit
from nexus.core.config import get_settings
from nexus.core.ratelimit import get_rate_limiter
from nexus.core.errors import AppError
from nexus.db.base import utcnow
from nexus.db.session import SessionLocal
from nexus.models import Agent, Approval, Message, Task, TaskEvent
from nexus.schemas.work import MessageOut
from nexus.services import chat
from nexus.services import voice as voice_svc
from nexus.services.auth import Principal, resolve_principal
from nexus.tasks.engine import aware

log = logging.getLogger("nexus.ws")
router = APIRouter(prefix="/ws", tags=["realtime"])

TICKET_TTL = 60
_used: dict[str, float] = {}
_used_lock = threading.Lock()


@router.post("/ticket", summary="Issue a single-use WebSocket ticket", dependencies=[Depends(limit("ws_ticket", 60))])
def issue_ticket(p: CurrentPrincipal) -> dict[str, Any]:
    s = get_settings()
    now = utcnow()
    token = jwt.encode(
        {"typ": "ws", "sid": str(p.session_id), "sub": str(p.user_id), "wid": str(p.workspace_id),
         "jti": uuid.uuid4().hex, "iat": int(now.timestamp()),
         "exp": int((now + timedelta(seconds=TICKET_TTL)).timestamp())},
        s.jwt_secret, algorithm=s.jwt_algorithm,
    )
    return {"ticket": token, "expires_in": TICKET_TTL}


def _consume_ticket(ticket: str) -> Principal:
    s = get_settings()
    try:
        claims = jwt.decode(ticket, s.jwt_secret, algorithms=[s.jwt_algorithm], options={"require": ["exp", "jti", "sid"]})
    except jwt.PyJWTError as exc:
        raise AppError("Invalid or expired ticket", code="unauthorized", status_code=401) from exc
    if claims.get("typ") != "ws":
        raise AppError("Invalid ticket", code="unauthorized", status_code=401)
    now = time.time()
    with _used_lock:
        for k in [k for k, exp in _used.items() if exp < now]:
            _used.pop(k, None)
        if claims["jti"] in _used:
            raise AppError("Ticket already used", code="unauthorized", status_code=401)
        _used[claims["jti"]] = claims["exp"]
    # Re-check the underlying session (revocation, disabled user) and load current permissions.
    access = jwt.encode(
        {**claims, "typ": "access"}, s.jwt_secret, algorithm=s.jwt_algorithm
    )
    db = SessionLocal()
    try:
        return resolve_principal(db, access)
    finally:
        db.close()


async def _accept(ws: WebSocket, permission: str) -> Principal | None:
    origin = ws.headers.get("origin")
    if origin and origin not in get_settings().cors_origins:
        await ws.close(code=4403, reason="origin not allowed")
        return None
    try:
        p = await anyio.to_thread.run_sync(_consume_ticket, ws.query_params.get("ticket", ""))
    except AppError as exc:
        await ws.close(code=4401, reason=exc.message)
        return None
    if not p.has(permission):
        await ws.close(code=4403, reason="permission denied")
        return None
    await ws.accept()
    return p


# ------------------------------------------------------------------ chat


def _prepare(p: Principal, cid: uuid.UUID, content: str, voice: dict | None) -> tuple[dict, dict | None]:
    """Store the user turn. For spoken turns, run the voice safety gate; a gated turn gets a
    deterministic reply and never reaches the model."""
    db = SessionLocal()
    try:
        conv = chat.get_conversation(db, workspace_id=p.workspace_id, user_id=p.user_id, conversation_id=cid)
        gated = None
        if voice is not None:
            if not p.has("voice:use"):
                raise AppError("Voice is not enabled for your role", code="forbidden", status_code=403)
            vs = voice_svc.session_for_conversation(db, conv.id)
            if vs is None or vs.user_id != p.user_id or vs.status != "active":
                raise AppError("No active voice session for this conversation", code="voice_session_inactive", status_code=409)
            raw = voice.get("confidence")
            confidence = float(raw) if isinstance(raw, int | float) and 0 <= raw <= 1 else None
            msg = chat.add_user_message(db, conv, content)
            analysis, reply = voice_svc.gate(db, conv=conv, text=content, confidence=confidence)
            msg.meta = voice_svc.voice_meta(analysis, confidence, str(vs.id))
            if reply is not None:
                gated = MessageOut.model_validate(reply).model_dump(mode="json")
        else:
            msg = chat.add_user_message(db, conv, content)
        db.commit()
        return MessageOut.model_validate(msg).model_dump(mode="json"), gated
    finally:
        db.close()


def _stream_worker(p: Principal, cid: uuid.UUID, loop: asyncio.AbstractEventLoop, q: asyncio.Queue, stop: threading.Event) -> None:
    db = SessionLocal()
    put = lambda item: asyncio.run_coroutine_threadsafe(q.put(item), loop).result()  # noqa: E731
    parts: list[str] = []
    try:
        conv = chat.get_conversation(db, workspace_id=p.workspace_id, user_id=p.user_id, conversation_id=cid)
        result: LLMResult | None = None
        for chunk in chat.stream_reply(db, conv):
            if stop.is_set():
                break
            if chunk.text:
                parts.append(chunk.text)
                put({"type": "delta", "text": chunk.text})
            if chunk.done:
                result = chunk.result
        if result is None:  # interrupted: keep what was said so the transcript stays truthful
            result = LLMResult(text="".join(parts), model="", provider="")
            msg = chat.save_assistant(db, conv, result)
            msg.meta = {**msg.meta, "interrupted": True}
        else:
            msg = chat.save_assistant(db, conv, result)
        db.commit()
        put({"type": "done", "message": MessageOut.model_validate(msg).model_dump(mode="json")})
    except LLMError as exc:
        db.rollback()
        put({"type": "error", "code": type(exc).__name__, "message": str(exc)})
    except AppError as exc:
        db.rollback()
        put({"type": "error", "code": exc.code, "message": exc.message})
    except Exception:
        db.rollback()
        log.exception("chat_stream_failed")
        put({"type": "error", "code": "internal_error", "message": "The reply failed; please try again."})
    finally:
        db.close()
        put(None)


@router.websocket("/chat")
async def chat_socket(ws: WebSocket) -> None:
    p = await _accept(ws, "chat:use")
    if p is None:
        return
    loop = asyncio.get_running_loop()
    # One reader owns the socket's receive side for the whole connection. Receives are never
    # cancelled (a cancelled receive can lose a message), "cancel" stops the reply in progress, and
    # every other message waits in `inbox` for its turn, so a follow-up sent the moment a reply
    # finishes is never dropped. `None` in the inbox means the client disconnected.
    inbox: asyncio.Queue = asyncio.Queue()
    current_stop: list[threading.Event] = []

    async def reader() -> None:
        try:
            while True:
                msg = await ws.receive_json()
                if isinstance(msg, dict) and msg.get("type") == "cancel":
                    if current_stop:
                        current_stop[0].set()
                    continue
                await inbox.put(msg)
        except (WebSocketDisconnect, RuntimeError, ValueError):
            if current_stop:
                current_stop[0].set()  # the client left mid-reply: stop generating
            await inbox.put(None)

    reader_task = asyncio.create_task(reader())
    try:
        while (data := await inbox.get()) is not None:
            if not isinstance(data, dict) or data.get("type") != "message":
                continue
            try:
                cid = uuid.UUID(str(data.get("conversation_id")))
                content = str(data.get("content", "")).strip()
                if not content or len(content) > 20000:
                    raise ValueError("content must be 1-20000 characters")
                voice = data.get("voice") if isinstance(data.get("voice"), dict) else None
                # Same per-user budget as the REST chat endpoint: every turn can call the model.
                get_rate_limiter().hit(f"user:chat:{p.user_id}", limit=max(1, int(30 * get_settings().user_rate_limit_scale)),
                                       window_seconds=60)
                ack, gated = await anyio.to_thread.run_sync(_prepare, p, cid, content, voice)
            except (ValueError, AppError) as exc:
                await ws.send_json({"type": "error", "code": getattr(exc, "code", "bad_request"), "message": getattr(exc, "message", str(exc))})
                continue
            await ws.send_json({"type": "ack", "message": ack})
            if gated is not None:  # voice safety gate answered; the model is not called
                await ws.send_json({"type": "done", "message": gated, "gated": True})
                continue
            q: asyncio.Queue = asyncio.Queue()
            stop = threading.Event()
            current_stop[:] = [stop]
            threading.Thread(target=_stream_worker, args=(p, cid, loop, q, stop), daemon=True).start()
            try:
                while (item := await q.get()) is not None:
                    if reader_task.done():
                        continue  # client gone: drain so the worker can save the partial reply
                    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                        await ws.send_json(item)
            finally:
                current_stop.clear()
    except WebSocketDisconnect:
        pass
    finally:
        reader_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader_task


# ------------------------------------------------------------------ events


def _poll_events(workspace_id: uuid.UUID, since, seen: set) -> tuple[list[dict], Any, dict[str, str]]:
    db = SessionLocal()
    try:
        rows = db.execute(
            select(TaskEvent, Task.goal_id, Task.title, Task.agent_name, Task.status)
            .join(Task, Task.id == TaskEvent.task_id)
            .where(Task.workspace_id == workspace_id, TaskEvent.created_at >= since)
            .order_by(TaskEvent.created_at)
            .limit(500)
        ).all()
        out = []
        latest = since
        for ev, goal_id, title, agent_name, status in rows:
            latest = max(latest, aware(ev.created_at))
            if ev.id in seen:
                continue
            seen.add(ev.id)
            out.append({
                "type": "task_event", "id": str(ev.id), "task_id": str(ev.task_id),
                "goal_id": str(goal_id) if goal_id else None, "task_title": title, "agent": agent_name,
                "task_status": status, "event_type": ev.event_type, "from_status": ev.from_status,
                "to_status": ev.to_status, "actor_type": ev.actor_type, "payload": ev.payload,
                "created_at": ev.created_at.isoformat(),
            })
        for ap in db.scalars(select(Approval).where(Approval.workspace_id == workspace_id, Approval.updated_at >= since)):
            key = (ap.id, ap.status)
            latest = max(latest, aware(ap.updated_at))
            if key in seen:
                continue
            seen.add(key)
            out.append({"type": "approval", "id": str(ap.id), "status": ap.status, "tool": ap.tool_name,
                        "risk_tier": ap.risk_tier, "summary": ap.action_summary, "task_id": str(ap.task_id),
                        "created_at": ap.created_at.isoformat()})
        agents = {a.name: (a.status if a.enabled else "disabled") for a in db.scalars(select(Agent).where(Agent.workspace_id == workspace_id))}
        return out, latest, agents
    finally:
        db.close()


@router.websocket("/events")
async def events_socket(ws: WebSocket) -> None:
    p = await _accept(ws, "tasks:read")
    if p is None:
        return
    since = utcnow()
    seen: set = set()
    last_agents: dict[str, str] = {}
    try:
        while True:
            events, since, agents = await anyio.to_thread.run_sync(_poll_events, p.workspace_id, since, seen)
            for e in events:
                await ws.send_json(e)
            if agents != last_agents:
                await ws.send_json({"type": "agent_status", "agents": agents})
                last_agents = agents
            if len(seen) > 5000:
                seen.clear()
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=1.0)  # also detects disconnects
            except TimeoutError:
                pass
    except WebSocketDisconnect:
        return
