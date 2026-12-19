"""Voice sessions: lifecycle, retention and the safety gate applied to every spoken turn."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from nexus.core.errors import AppError, NotFound
from nexus.db.base import utcnow
from nexus.models import Conversation, Message, VoiceSession
from nexus.services import audit
from nexus.voice.safety import VoiceAnalysis, analyze

RETENTION = ("keep", "30d", "none")


def get_session(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, session_id: uuid.UUID) -> VoiceSession:
    vs = db.scalar(select(VoiceSession).where(
        VoiceSession.id == session_id, VoiceSession.workspace_id == workspace_id, VoiceSession.user_id == user_id))
    if vs is None:
        raise NotFound("Voice session not found")
    return vs


def create_session(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, mode: str, stt: str, tts: str,
                   voice: str | None, transcript_retention: str) -> VoiceSession:
    # One live voice session per user: a session abandoned by a reload or closed tab is ended here,
    # which also applies its transcript-retention rule.
    for old in db.scalars(select(VoiceSession).where(VoiceSession.user_id == user_id, VoiceSession.status == "active")):
        end_session(db, old)
        old.meta = {**old.meta, "ended_reason": "superseded"}
    conv = Conversation(workspace_id=workspace_id, user_id=user_id, channel="voice",
                        title=f"Voice session {utcnow().strftime('%Y-%m-%d %H:%M')} UTC")
    db.add(conv)
    db.flush()
    vs = VoiceSession(workspace_id=workspace_id, user_id=user_id, conversation_id=conv.id, status="active", mode=mode,
                      stt_provider=stt, tts_provider=tts, voice=voice, transcript_retention=transcript_retention,
                      audio_retention="none", meta={})
    db.add(vs)
    db.flush()
    audit.record(db, action="voice.session_start", outcome="success", actor_type="user", actor_id=user_id,
                 workspace_id=workspace_id, resource_type="voice_session", resource_id=vs.id,
                 details={"mode": mode, "stt": stt, "tts": tts, "transcript_retention": transcript_retention})
    return vs


def delete_transcript(db: Session, vs: VoiceSession) -> int:
    if vs.conversation_id is None:
        return 0
    res = db.execute(delete(Message).where(Message.conversation_id == vs.conversation_id))
    return res.rowcount or 0


def end_session(db: Session, vs: VoiceSession) -> VoiceSession:
    if vs.status == "ended":
        raise AppError("Voice session already ended", code="voice_session_ended", status_code=409)
    vs.status, vs.ended_at = "ended", utcnow()
    meta = dict(vs.meta or {})
    if vs.transcript_retention == "none":
        meta["transcript_deleted"] = delete_transcript(db, vs)
    elif vs.transcript_retention == "30d":
        meta["purge_after"] = (utcnow() + timedelta(days=30)).isoformat()
    vs.meta = meta
    audit.record(db, action="voice.session_end", outcome="success", actor_type="user", actor_id=vs.user_id,
                 workspace_id=vs.workspace_id, resource_type="voice_session", resource_id=vs.id,
                 details={"transcript_retention": vs.transcript_retention})
    return vs


def purge_due_transcripts(db: Session) -> int:
    now = utcnow().isoformat()
    n = 0
    for vs in db.scalars(select(VoiceSession).where(VoiceSession.status == "ended", VoiceSession.transcript_retention == "30d")):
        due = (vs.meta or {}).get("purge_after")
        if due and due <= now and not (vs.meta or {}).get("transcript_deleted"):
            n += delete_transcript(db, vs)
            vs.meta = {**vs.meta, "transcript_deleted": True}
    return n


def session_for_conversation(db: Session, conversation_id: uuid.UUID) -> VoiceSession | None:
    return db.scalar(select(VoiceSession).where(VoiceSession.conversation_id == conversation_id))


def gate(db: Session, *, conv: Conversation, text: str, confidence: float | None) -> tuple[VoiceAnalysis, Message | None]:
    """Run the voice safety gate. Returns (analysis, assistant_reply). A reply means the model is NOT called."""
    a = analyze(text, confidence)
    reply: str | None = None
    if a.intent == "approval_attempt" or (a.intent == "sensitive" and (a.negated or not a.needs_clarification)):
        reply = a.readback
    elif a.needs_clarification:
        reply = a.clarification
    if reply is None:
        return a, None
    msg = Message(conversation_id=conv.id, role="assistant", content=reply, agent_name="voice_safety",
                  meta={"voice_safety": True, "intent": a.intent, "suggest_goal": a.intent == "sensitive" and not a.negated
                        and not a.needs_clarification, "analysis": a.as_dict()})
    db.add(msg)
    db.flush()
    audit.record(db, action=f"voice.{'approval_attempt' if a.intent == 'approval_attempt' else 'gated'}",
                 outcome="denied" if a.intent == "approval_attempt" else "success", actor_type="user",
                 actor_id=conv.user_id, workspace_id=conv.workspace_id, resource_type="conversation",
                 resource_id=conv.id, details={"intent": a.intent, "action": a.action,
                                               "clarification": a.needs_clarification, "confidence": confidence})
    return a, msg


def voice_meta(analysis: VoiceAnalysis | None, confidence: float | None, session_id: str | None) -> dict[str, Any]:
    return {"voice": {"confidence": confidence, "session_id": session_id,
                      "intent": analysis.intent if analysis else None}}
