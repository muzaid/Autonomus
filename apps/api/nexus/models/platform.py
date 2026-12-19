"""Audit log, memory, knowledge, integrations, local nodes, job leases and voice sessions."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from nexus.db.base import Base, JSONType, Timestamps, UTCDateTime, UUIDPk, utcnow


class AuditLog(UUIDPk, Base):
    """Append-only. ORM updates/deletes are blocked in code and by a PostgreSQL trigger."""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_workspace_created", "workspace_id", "created_at"),)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    actor_type: Mapped[str] = mapped_column(String(20))  # user | agent | system | node | anonymous
    actor_id: Mapped[str | None] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100), index=True)
    resource_type: Mapped[str | None] = mapped_column(String(60))
    resource_id: Mapped[str | None] = mapped_column(String(100))
    outcome: Mapped[str] = mapped_column(String(20))  # success | failure | denied
    payload_hash: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSONType, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Memory(UUIDPk, Timestamps, Base):
    __tablename__ = "memories"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(String(20))  # short_term | long_term | knowledge
    kind: Mapped[str] = mapped_column(String(30), default="fact")  # preference | project | goal | decision | fact
    content: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(30), default="user")  # user | agent | document | conversation
    source_ref: Mapped[str | None] = mapped_column(String(300))
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    embedding: Mapped[list | None] = mapped_column(JSONType)  # pgvector column planned for Phase 8
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class KnowledgeDocument(UUIDPk, Timestamps, Base):
    __tablename__ = "knowledge_documents"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(300))
    mime_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64))
    text_content: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="indexed")
    meta: Mapped[dict] = mapped_column("metadata", JSONType, default=dict)


class Integration(UUIDPk, Timestamps, Base):
    __tablename__ = "integrations"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(60))
    display_name: Mapped[str] = mapped_column(String(100))
    # Reference into the secret store; raw tokens are never stored in this table.
    encrypted_token_ref: Mapped[str | None] = mapped_column(String(300))
    scopes: Mapped[list] = mapped_column(JSONType, default=list)
    config: Mapped[dict] = mapped_column(JSONType, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="not_configured")
    last_health_check: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)


class LocalNode(UUIDPk, Timestamps, Base):
    __tablename__ = "local_nodes"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    enrollment_code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    enrollment_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    device_public_key: Mapped[str | None] = mapped_column(Text)
    credential_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    capabilities: Mapped[list] = mapped_column(JSONType, default=list)
    allowed_paths: Mapped[list] = mapped_column(JSONType, default=list)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|active|revoked|quarantined
    platform: Mapped[str | None] = mapped_column(String(100))
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class JobLease(UUIDPk, Base):
    __tablename__ = "job_leases"
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("local_nodes.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    capability: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    signed_payload_hash: Mapped[str] = mapped_column(String(64))
    signature: Mapped[str] = mapped_column(String(200))
    nonce: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|leased|succeeded|failed|expired|cancelled
    result: Mapped[dict | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())


class VoiceSession(UUIDPk, Timestamps, Base):
    __tablename__ = "voice_sessions"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), default="idle")
    mode: Mapped[str] = mapped_column(String(20), default="push_to_talk")
    stt_provider: Mapped[str] = mapped_column(String(40), default="browser")
    tts_provider: Mapped[str] = mapped_column(String(40), default="browser")
    voice: Mapped[str | None] = mapped_column(String(100))
    transcript_retention: Mapped[str] = mapped_column(String(20), default="workspace_default")
    audio_retention: Mapped[str] = mapped_column(String(20), default="none")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    meta: Mapped[dict] = mapped_column("metadata", JSONType, default=dict)
