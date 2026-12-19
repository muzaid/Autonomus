from __future__ import annotations

import base64
import binascii
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from nexus.api.deps import DB, client_ip, require, limit
from nexus.core.config import get_settings
from nexus.core.errors import AppError
from nexus.models import Message, VoiceSession
from nexus.schemas.common import Page
from nexus.schemas.work import MessageOut
from nexus.services import audit
from nexus.services import voice as svc
from nexus.services.auth import Principal
from nexus.voice import providers
from nexus.voice.safety import analyze

router = APIRouter(prefix="/voice", tags=["voice"])
Voice = Annotated[Principal, Depends(require("voice:use"))]
Provider = Literal["browser", "openai_compatible"]
Retention = Literal["keep", "30d", "none"]


class SessionCreate(BaseModel):
    mode: Literal["push_to_talk", "hands_free"] = "push_to_talk"
    stt_provider: Provider = "browser"
    tts_provider: Provider = "browser"
    voice: str | None = Field(default=None, max_length=100)
    transcript_retention: Retention = "keep"


class SessionPatch(BaseModel):
    mode: Literal["push_to_talk", "hands_free"] | None = None
    stt_provider: Provider | None = None
    tts_provider: Provider | None = None
    voice: str | None = Field(default=None, max_length=100)
    transcript_retention: Retention | None = None


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    conversation_id: uuid.UUID | None
    status: str
    mode: str
    stt_provider: str
    tts_provider: str
    voice: str | None
    transcript_retention: str
    audio_retention: str
    started_at: datetime
    ended_at: datetime | None
    meta: dict[str, Any]


class SessionDetail(SessionOut):
    messages: list[MessageOut]


def _get(db, p: Principal, sid: uuid.UUID) -> VoiceSession:
    return svc.get_session(db, workspace_id=p.workspace_id, user_id=p.user_id, session_id=sid)


def _check_provider(name: str | None) -> None:
    if name == "openai_compatible" and not providers.server_audio_configured():
        raise AppError("Server speech needs NEXUS_OPENAI_API_KEY; use the browser provider instead",
                       code="provider_not_configured", status_code=503)


@router.get("/providers", summary="Speech providers available for voice sessions")
def list_providers(_: Voice) -> dict[str, Any]:
    server = providers.server_audio_configured()
    note = "Runs in your browser (Web Speech API). In Chrome and Edge, recognition audio is processed by the browser vendor's speech service."
    return {
        "stt": [{"name": "browser", "available": "client", "note": note},
                {"name": "openai_compatible", "available": server, "note": "Recorded audio is sent to the configured OpenAI-compatible API and never stored."}],
        "tts": [{"name": "browser", "available": "client", "note": "Uses voices installed in your browser or OS."},
                {"name": "openai_compatible", "available": server, "note": "Server-generated speech."}],
        "server_voices": providers.SERVER_VOICES if server else [],
        "audio_retention": "none",
    }


@router.post("/sessions", response_model=SessionOut, status_code=201, summary="Start a voice session", dependencies=[Depends(limit("voice", 30))])
def create_session(body: SessionCreate, db: DB, p: Voice) -> SessionOut:
    _check_provider(body.stt_provider)
    _check_provider(body.tts_provider)
    vs = svc.create_session(db, workspace_id=p.workspace_id, user_id=p.user_id, mode=body.mode, stt=body.stt_provider,
                            tts=body.tts_provider, voice=body.voice, transcript_retention=body.transcript_retention)
    return SessionOut.model_validate(vs)


@router.get("/sessions", response_model=Page[SessionOut])
def list_sessions(db: DB, p: Voice, limit: Annotated[int, Query(ge=1, le=100)] = 30,
                  offset: Annotated[int, Query(ge=0)] = 0) -> Page[SessionOut]:
    q = select(VoiceSession).where(VoiceSession.workspace_id == p.workspace_id, VoiceSession.user_id == p.user_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(VoiceSession.started_at.desc()).limit(limit).offset(offset))
    return Page(items=[SessionOut.model_validate(v) for v in rows], total=total, limit=limit, offset=offset)


@router.get("/sessions/{sid}", response_model=SessionDetail)
def get_session(sid: uuid.UUID, db: DB, p: Voice) -> SessionDetail:
    vs = _get(db, p, sid)
    msgs = db.scalars(select(Message).where(Message.conversation_id == vs.conversation_id).order_by(Message.created_at)) if vs.conversation_id else []
    return SessionDetail(**SessionOut.model_validate(vs).model_dump(), messages=[MessageOut.model_validate(m) for m in msgs])


@router.patch("/sessions/{sid}", response_model=SessionOut)
def update_session(sid: uuid.UUID, body: SessionPatch, db: DB, p: Voice) -> SessionOut:
    vs = _get(db, p, sid)
    changes = body.model_dump(exclude_unset=True)
    _check_provider(changes.get("stt_provider"))
    _check_provider(changes.get("tts_provider"))
    for k, v in changes.items():
        setattr(vs, k, v)
    db.flush()
    return SessionOut.model_validate(vs)


@router.post("/sessions/{sid}/end", response_model=SessionOut, summary="End a session (applies transcript retention)")
def end_session(sid: uuid.UUID, db: DB, p: Voice) -> SessionOut:
    return SessionOut.model_validate(svc.end_session(db, _get(db, p, sid)))


@router.delete("/sessions/{sid}/transcript", summary="Delete this session's transcript now")
def delete_transcript(sid: uuid.UUID, request: Request, db: DB, p: Voice) -> dict[str, int]:
    vs = _get(db, p, sid)
    n = svc.delete_transcript(db, vs)
    vs.meta = {**(vs.meta or {}), "transcript_deleted": True}
    audit.record(db, action="voice.transcript_delete", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="voice_session", resource_id=vs.id,
                 details={"messages": n}, ip=client_ip(request))
    return {"deleted": n}


class AnalyzeBody(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    confidence: float | None = Field(default=None, ge=0, le=1)


@router.post("/analyze", summary="Preview the voice safety analysis for an utterance (no side effects)")
def analyze_utterance(body: AnalyzeBody, _: Voice) -> dict[str, Any]:
    return analyze(body.text, body.confidence).as_dict()


class STTBody(BaseModel):
    audio_base64: str = Field(min_length=8)
    mime_type: str = Field(default="audio/webm", max_length=100, pattern=r"^audio/[\w.+-]+(;.*)?$")
    language: str | None = Field(default=None, max_length=10)


@router.post("/stt", summary="Transcribe audio with the server speech provider (audio is not stored)", dependencies=[Depends(limit("speech", 30))])
def speech_to_text(body: STTBody, _: Voice) -> dict[str, Any]:
    try:
        audio = base64.b64decode(body.audio_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError("audio_base64 is not valid base64", code="bad_audio", status_code=422) from exc
    if len(audio) > get_settings().voice_max_audio_bytes:
        raise AppError("Audio is too large", code="audio_too_large", status_code=413)
    t = providers.get_stt().transcribe(audio, body.mime_type, body.language)
    return {"text": t.text, "language": t.language, "confidence": t.confidence}


class TTSBody(BaseModel):
    text: str = Field(min_length=1, max_length=4096)
    voice: str | None = Field(default=None, max_length=100)


@router.post("/tts", summary="Synthesize speech with the server provider", response_class=Response, dependencies=[Depends(limit("speech", 60))])
def text_to_speech(body: TTSBody, _: Voice) -> Response:
    if body.voice and body.voice not in providers.SERVER_VOICES:
        raise AppError("Unknown voice", code="bad_voice", status_code=422)
    audio, ctype = providers.get_tts().synthesize(body.text, body.voice)
    return Response(content=audio, media_type=ctype, headers={"Cache-Control": "no-store"})
