"""Audit log, memory, knowledge, integrations, local nodes, job leases and voice sessions."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy import true as sa_true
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
    # Semantic search: vector from the configured embeddings model (JSON list of floats), and which
    # model made it. NULL = not embedded yet (the worker fills it in).
    embedding: Mapped[list | None] = mapped_column(JSONType)
    embedding_model: Mapped[str | None] = mapped_column(String(120))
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


class KnowledgeChunk(UUIDPk, Base):
    """A passage of a knowledge document, the unit semantic search compares against."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (Index("ix_knowledge_chunks_document_idx", "document_id", "idx"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"))
    idx: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list | None] = mapped_column(JSONType)
    embedding_model: Mapped[str | None] = mapped_column(String(120), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Integration(UUIDPk, Timestamps, Base):
    """A connector set up in one workspace. Lifecycle: configured (saved, untested) -> connected
    (connection test passed) | error (test or a call failed). Agents can use it only when it is
    enabled, connected and the tool's scope is granted."""

    __tablename__ = "integrations"
    __table_args__ = (UniqueConstraint("workspace_id", "provider", name="uq_integrations_workspace_provider"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(60))  # connector key, e.g. "github"
    display_name: Mapped[str] = mapped_column(String(100))
    # Reference into `integration_secrets`; raw credentials are never stored in this table.
    encrypted_token_ref: Mapped[str | None] = mapped_column(String(300))
    scopes: Mapped[list] = mapped_column(JSONType, default=list)  # granted scope keys
    config: Mapped[dict] = mapped_column(JSONType, default=dict)  # non-secret settings only
    status: Mapped[str] = mapped_column(String(20), default="not_configured")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    health_detail: Mapped[str | None] = mapped_column(String(500))
    last_health_check: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class IntegrationSecret(Base):
    """Encrypted credentials for one integration (Fernet ciphertext; see nexus.core.secretbox)."""

    __tablename__ = "integration_secrets"
    integration_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("integrations.id", ondelete="CASCADE"),
                                                      primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    key_id: Mapped[str] = mapped_column(String(20))
    fields: Mapped[list] = mapped_column(JSONType, default=list)  # names of the stored fields (not values)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class LocalNode(UUIDPk, Timestamps, Base):
    """A paired device. Lifecycle: pairing -> pending (device registered) -> active (admin confirmed)
    -> paused / quarantined / revoked. Only `active` nodes can claim jobs; `revoked` is permanent."""

    __tablename__ = "local_nodes"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # One-time pairing code (SHA-256 only); cleared once a device registers with it.
    enrollment_code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    enrollment_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    device_public_key: Mapped[str | None] = mapped_column(Text)  # base64 raw Ed25519
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    credential_hash: Mapped[str | None] = mapped_column(String(64), unique=True)  # unused: nodes sign requests
    # What the device says it can do, and the folders it offers (unverified until an admin grants them).
    reported_capabilities: Mapped[list] = mapped_column(JSONType, default=list)
    reported_paths: Mapped[list] = mapped_column(JSONType, default=list)
    # What an administrator granted: capability codes and [{"name", "path", "writable"}] roots.
    capabilities: Mapped[list] = mapped_column(JSONType, default=list)
    allowed_paths: Mapped[list] = mapped_column(JSONType, default=list)
    status: Mapped[str] = mapped_column(String(20), default="pairing", index=True)
    status_reason: Mapped[str | None] = mapped_column(String(500))
    platform: Mapped[str | None] = mapped_column(String(100))
    agent_version: Mapped[str | None] = mapped_column(String(40))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    registered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class JobLease(UUIDPk, Base):
    """A signed unit of work for one node. queued -> leased -> succeeded | failed; or expired | cancelled."""

    __tablename__ = "job_leases"
    __table_args__ = (Index("ix_job_leases_node_status", "node_id", "status"),)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("local_nodes.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    tool_execution_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tool_executions.id", ondelete="SET NULL"),
                                                                 index=True)
    capability: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)  # the exact signed envelope
    signed_payload_hash: Mapped[str] = mapped_column(String(64))
    signature: Mapped[str] = mapped_column(String(200))
    nonce: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    result: Mapped[dict | None] = mapped_column(JSONType)
    error: Mapped[str | None] = mapped_column(Text)
    receipt_signature: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())  # claim deadline (also signed)
    leased_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class NodeRequestNonce(Base):
    """Replay protection: every signed node request nonce is accepted once."""

    __tablename__ = "node_request_nonces"
    node_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("local_nodes.id", ondelete="CASCADE"), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)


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
