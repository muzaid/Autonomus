from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from nexus.api.deps import DB, client_ip, require, limit
from nexus.core.errors import NotFound
from nexus.db.base import utcnow
from nexus.models import Goal, KnowledgeDocument, Memory, Task, ToolExecution
from nexus.schemas.common import Page
from nexus.services import audit
from nexus.services import knowledge as kb
from nexus.services.auth import Principal

router = APIRouter(tags=["memory & knowledge"])
MemRead = Annotated[Principal, Depends(require("memory:read"))]
MemWrite = Annotated[Principal, Depends(require("memory:write"))]
DocWrite = Annotated[Principal, Depends(require("knowledge:write"))]

MAX_DOC_CHARS = 1_000_000


class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=5000)
    scope: Literal["short_term", "long_term", "knowledge"] = "long_term"
    kind: Literal["preference", "project", "goal", "decision", "fact"] = "fact"
    private: bool = Field(default=True, description="Private to you (default) or shared with the workspace")
    retention_days: int | None = Field(default=None, ge=1, le=3650, description="Delete automatically after N days")
    source_ref: str | None = Field(default=None, max_length=300)


class MemoryPatch(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=5000)
    kind: Literal["preference", "project", "goal", "decision", "fact"] | None = None
    retention_days: int | None = Field(default=None, ge=0, le=3650, description="0 removes the expiry")
    confidence: float | None = Field(default=None, ge=0, le=1)


class MemoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    content: str
    scope: str
    kind: str
    private: bool = False
    source_type: str
    source_ref: str | None
    confidence: float
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


def _mem_out(m: Memory) -> MemoryOut:
    return MemoryOut.model_validate(m).model_copy(update={"private": m.user_id is not None})


def _get_mem(db, p: Principal, mid: uuid.UUID, *, for_write: bool) -> Memory:
    m = db.scalar(kb.visible_memories(p.workspace_id, p.user_id).where(Memory.id == mid))
    if m is None:
        raise NotFound("Memory not found")
    if for_write and m.user_id is None and not p.has("workspace:manage") and m.source_ref != f"user:{p.user_id}":
        # Shared memories can be changed by their author or a workspace admin.
        raise NotFound("Memory not found")
    return m


@router.get("/memory", response_model=Page[MemoryOut], summary="List or search your visible memories")
def list_memory(db: DB, p: MemRead, q: str | None = None, scope: str | None = None, kind: str | None = None,
                limit: Annotated[int, Query(ge=1, le=200)] = 50, offset: Annotated[int, Query(ge=0)] = 0) -> Page[MemoryOut]:
    base = kb.visible_memories(p.workspace_id, p.user_id)
    if scope:
        base = base.where(Memory.scope == scope)
    if kind:
        base = base.where(Memory.kind == kind)
    if q:
        for t in kb.tokens(q)[:10]:
            base = base.where(func.lower(Memory.content).contains(t))
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    rows = db.scalars(base.order_by(Memory.updated_at.desc()).limit(limit).offset(offset))
    return Page(items=[_mem_out(m) for m in rows], total=total, limit=limit, offset=offset)


@router.post("/memory", response_model=MemoryOut, status_code=201, dependencies=[Depends(limit("memory", 60))])
def create_memory(body: MemoryIn, request: Request, db: DB, p: MemWrite) -> MemoryOut:
    kb.check_no_secrets(body.content)
    m = Memory(
        workspace_id=p.workspace_id, user_id=p.user_id if body.private else None, scope=body.scope, kind=body.kind,
        content=body.content, source_type="user", source_ref=body.source_ref or f"user:{p.user_id}", confidence=1.0,
        expires_at=utcnow() + timedelta(days=body.retention_days) if body.retention_days else None,
    )
    db.add(m)
    db.flush()
    audit.record(db, action="memory.create", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="memory", resource_id=m.id,
                 details={"scope": m.scope, "private": body.private}, ip=client_ip(request))
    return _mem_out(m)


@router.patch("/memory/{mid}", response_model=MemoryOut, summary="Correct a memory")
def update_memory(mid: uuid.UUID, body: MemoryPatch, request: Request, db: DB, p: MemWrite) -> MemoryOut:
    m = _get_mem(db, p, mid, for_write=True)
    if body.content is not None:
        kb.check_no_secrets(body.content)
        if body.content != m.content:
            m.embedding, m.embedding_model = None, None  # re-embedded by the worker
        m.content = body.content
    if body.kind is not None:
        m.kind = body.kind
    if body.confidence is not None:
        m.confidence = body.confidence
    if body.retention_days is not None:
        m.expires_at = None if body.retention_days == 0 else utcnow() + timedelta(days=body.retention_days)
    db.flush()
    audit.record(db, action="memory.update", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="memory", resource_id=m.id, ip=client_ip(request))
    return _mem_out(m)


@router.delete("/memory/{mid}", status_code=204)
def delete_memory(mid: uuid.UUID, request: Request, db: DB, p: MemWrite) -> Response:
    m = _get_mem(db, p, mid, for_write=True)
    db.delete(m)
    audit.record(db, action="memory.delete", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="memory", resource_id=mid, ip=client_ip(request))
    return Response(status_code=204)


@router.get("/memory/export", summary="Export every memory visible to you as JSON")
def export_memory(request: Request, db: DB, p: MemRead) -> dict[str, Any]:
    rows = db.scalars(kb.visible_memories(p.workspace_id, p.user_id).order_by(Memory.created_at))
    items = [_mem_out(m).model_dump(mode="json") for m in rows]
    audit.record(db, action="memory.export", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="memory", details={"count": len(items)}, ip=client_ip(request))
    return {"exported_at": utcnow().isoformat(), "count": len(items), "memories": items}


@router.delete("/memory", summary="Delete all of your private memories")
def delete_my_memories(request: Request, db: DB, p: MemWrite) -> dict[str, int]:
    rows = list(db.scalars(select(Memory).where(Memory.workspace_id == p.workspace_id, Memory.user_id == p.user_id)))
    for m in rows:
        db.delete(m)
    audit.record(db, action="memory.delete_all", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="memory", details={"count": len(rows)}, ip=client_ip(request))
    return {"deleted": len(rows)}


# ----------------------------------------------------------------- documents


class DocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, max_length=MAX_DOC_CHARS)
    mime_type: Literal["text/plain", "text/markdown", "text/csv", "application/json"] = "text/plain"


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    title: str
    mime_type: str
    size_bytes: int
    status: str
    meta: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    created_by_agent: str | None = None


class DocumentDetail(DocumentOut):
    text_content: str | None


def _doc_out(d: KnowledgeDocument, cls=DocumentOut):
    return cls.model_validate(d).model_copy(update={"created_by_agent": (d.meta or {}).get("created_by_agent")})


def _get_doc(db, p: Principal, did: uuid.UUID) -> KnowledgeDocument:
    d = db.scalar(kb.visible_documents(p.workspace_id).where(KnowledgeDocument.id == did))
    if d is None:
        raise NotFound("Document not found")
    return d


@router.get("/knowledge/documents", response_model=Page[DocumentOut])
def list_documents(db: DB, p: MemRead, status: str | None = None,
                   limit: Annotated[int, Query(ge=1, le=200)] = 100, offset: Annotated[int, Query(ge=0)] = 0) -> Page[DocumentOut]:
    q = kb.visible_documents(p.workspace_id)
    if status:
        q = q.where(KnowledgeDocument.status == status)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(KnowledgeDocument.updated_at.desc()).limit(limit).offset(offset))
    return Page(items=[_doc_out(d) for d in rows], total=total, limit=limit, offset=offset)


@router.post("/knowledge/documents", response_model=DocumentDetail, status_code=201, dependencies=[Depends(limit("documents", 30))],
             summary="Add a text document (the browser reads .txt/.md/.csv/.json files and sends their text)")
def create_document(body: DocumentIn, request: Request, db: DB, p: DocWrite) -> DocumentDetail:
    kb.check_no_secrets(body.title, body.content)
    raw = body.content.encode()
    d = KnowledgeDocument(workspace_id=p.workspace_id, uploaded_by=p.user_id, title=body.title, mime_type=body.mime_type,
                          size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(), text_content=body.content,
                          status="indexed", meta={"source": "upload"})
    db.add(d)
    db.flush()
    kb.index_document(db, d)  # passages for semantic search (embedded in the background)
    audit.record(db, action="knowledge.upload", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="document", resource_id=d.id,
                 details={"size": d.size_bytes, "mime": d.mime_type}, ip=client_ip(request))
    return _doc_out(d, DocumentDetail)


@router.get("/knowledge/documents/{did}", response_model=DocumentDetail)
def get_document(did: uuid.UUID, db: DB, p: MemRead) -> DocumentDetail:
    return _doc_out(_get_doc(db, p, did), DocumentDetail)


@router.delete("/knowledge/documents/{did}", status_code=204)
def delete_document(did: uuid.UUID, request: Request, db: DB, p: DocWrite) -> Response:
    d = _get_doc(db, p, did)
    db.delete(d)
    audit.record(db, action="knowledge.delete", outcome="success", actor_type="user", actor_id=p.user_id,
                 workspace_id=p.workspace_id, resource_type="document", resource_id=did, ip=client_ip(request))
    return Response(status_code=204)


@router.get("/knowledge/search", summary="Search your memories and workspace documents (keyword, semantic or both)")
def search_knowledge(db: DB, p: MemRead, q: Annotated[str, Query(min_length=1, max_length=500)],
                     limit: Annotated[int, Query(ge=1, le=50)] = 20,
                     mode: Annotated[Literal["auto", "keyword", "semantic"], Query()] = "auto") -> dict[str, Any]:
    from nexus.ai import embeddings

    hits, used, note = kb.search_with_mode(db, workspace_id=p.workspace_id, user_id=p.user_id, query=q, limit=limit,
                                           mode=mode)
    return {"query": q, "mode": used, "note": note, "semantic_available": embeddings.configured(),
            "results": [h.__dict__ for h in hits]}


# ----------------------------------------------------------------- research


@router.get("/research/sources", summary="Web pages agents actually fetched, with the goal they served")
def research_sources(db: DB, p: Annotated[Principal, Depends(require("tasks:read"))],
                     limit: Annotated[int, Query(ge=1, le=200)] = 100) -> dict[str, Any]:
    rows = db.execute(
        select(ToolExecution, Task.title, Task.goal_id, Goal.title)
        .join(Task, Task.id == ToolExecution.task_id)
        .outerjoin(Goal, Goal.id == Task.goal_id)
        .where(ToolExecution.workspace_id == p.workspace_id, ToolExecution.tool_name == "web_fetch")
        .order_by(ToolExecution.started_at.desc())
        .limit(limit)
    ).all()
    out = []
    for ex, task_title, goal_id, goal_title in rows:
        res = ex.result or {}
        out.append({
            "id": str(ex.id), "url": ex.args.get("url"), "final_url": res.get("url"), "title": res.get("title"),
            "status": ex.status, "http_status": res.get("status"), "error": ex.error,
            "excerpt": (res.get("text") or "")[:280], "agent": ex.agent_name, "task_title": task_title,
            "goal_id": str(goal_id) if goal_id else None, "goal_title": goal_title,
            "fetched_at": ex.started_at.isoformat(),
        })
    return {"sources": out}
