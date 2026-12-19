"""Workspace tools: save_draft (T1, reversible) and delete_document (T3, destructive)."""

from __future__ import annotations

import hashlib
import uuid

from pydantic import BaseModel, Field
from sqlalchemy import select

from nexus.models import KnowledgeDocument
from nexus.tools.base import ToolContext, ToolError


class SaveDraftInput(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, max_length=100_000)


class SaveDraftOutput(BaseModel):
    document_id: str
    title: str
    created: bool


def save_draft(ctx: ToolContext, args: SaveDraftInput) -> SaveDraftOutput:
    # Idempotent: the same task/tool call never creates two drafts.
    existing = ctx.db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.workspace_id == ctx.workspace_id,
            KnowledgeDocument.sha256 == hashlib.sha256(ctx.idempotency_key.encode()).hexdigest(),
        )
    )
    if existing:
        return SaveDraftOutput(document_id=str(existing.id), title=existing.title, created=False)
    doc = KnowledgeDocument(
        workspace_id=ctx.workspace_id, uploaded_by=ctx.owner_user_id, title=args.title, mime_type="text/markdown",
        size_bytes=len(args.content.encode()), sha256=hashlib.sha256(ctx.idempotency_key.encode()).hexdigest(),
        text_content=args.content, status="draft",
        meta={"kind": "draft", "created_by_agent": ctx.agent_name, "task_id": str(ctx.task_id)},
    )
    ctx.db.add(doc)
    ctx.db.flush()
    return SaveDraftOutput(document_id=str(doc.id), title=doc.title, created=True)


class DeleteDocumentInput(BaseModel):
    document_id: str = Field(min_length=36, max_length=36)


class DeleteDocumentOutput(BaseModel):
    document_id: str
    title: str
    deleted: bool


def delete_document(ctx: ToolContext, args: DeleteDocumentInput) -> DeleteDocumentOutput:
    try:
        doc_id = uuid.UUID(args.document_id)
    except ValueError as exc:
        raise ToolError("Invalid document id") from exc
    doc = ctx.db.scalar(
        select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id, KnowledgeDocument.workspace_id == ctx.workspace_id)
    )
    if doc is None:
        raise ToolError("Document not found in this workspace")
    title = doc.title
    ctx.db.delete(doc)
    ctx.db.flush()
    return DeleteDocumentOutput(document_id=args.document_id, title=title, deleted=True)


class SearchKnowledgeInput(BaseModel):
    query: str = Field(min_length=2, max_length=500)


class KnowledgeHit(BaseModel):
    type: str
    id: str
    title: str
    snippet: str


class SearchKnowledgeOutput(BaseModel):
    results: list[KnowledgeHit]


def search_knowledge(ctx: ToolContext, args: SearchKnowledgeInput) -> SearchKnowledgeOutput:
    from nexus.services.knowledge import search

    # Acts on behalf of the goal owner: shared workspace items plus that owner's private memories.
    hits = search(ctx.db, workspace_id=ctx.workspace_id, user_id=ctx.owner_user_id, query=args.query, limit=8)
    return SearchKnowledgeOutput(results=[KnowledgeHit(type=h.type, id=h.id, title=h.title, snippet=h.snippet) for h in hits])
