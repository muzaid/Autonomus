"""Memory and knowledge: storage rules, visibility, secret guard and keyword search.

Visibility: a memory with user_id=NULL is shared with the workspace; a memory with a user_id is
private to that user. Knowledge documents are workspace-wide. Every query is workspace-scoped and
filters out expired items *before* ranking.

Search: keyword matching (token overlap, title boost) always works. When an embeddings model is
configured, memories and document passages are embedded by the worker and search also ranks by
meaning; "auto" mode fuses both rankings (reciprocal rank fusion) and falls back to keywords, saying
so, if the embeddings service is unavailable. Vectors are compared in-process (no pgvector).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
import logging
from typing import Any, Literal

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from nexus.core.errors import AppError
from nexus.db.base import utcnow
from nexus.models import KnowledgeChunk, KnowledgeDocument, Memory

SECRET_PATTERNS = [
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),  # JWT
    re.compile(r"(?i)\b(password|passwd|pwd|passcode|api[_ -]?key|secret|access[_ -]?token|private[_ -]?key)\s*[:=]\s*\S{4,}"),
    re.compile(r"\b(?:\d[ -]?){13,16}\b(?=.*(?i:card|visa|mastercard|cvv|expir))"),
]


class SecretDetected(AppError):
    status_code, code = 422, "secret_detected"


def check_no_secrets(*texts: str | None) -> None:
    for text in texts:
        if not text:
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                raise SecretDetected(
                    "This looks like it contains a password, key or other secret. NEXUS does not store secrets in "
                    "memory or knowledge; remove it and try again."
                )


def visible_memories(workspace_id: uuid.UUID, user_id: uuid.UUID):
    now = utcnow()
    return select(Memory).where(
        Memory.workspace_id == workspace_id,
        or_(Memory.user_id.is_(None), Memory.user_id == user_id),
        or_(Memory.expires_at.is_(None), Memory.expires_at > now),
    )


def visible_documents(workspace_id: uuid.UUID):
    return select(KnowledgeDocument).where(KnowledgeDocument.workspace_id == workspace_id)


_TOKEN = re.compile(r"[\w']+", re.UNICODE)


def tokens(text: str) -> list[str]:
    return [t for t in (m.group(0).lower() for m in _TOKEN.finditer(text)) if len(t) > 1]


def _snippet(text: str, terms: list[str], width: int = 220) -> str:
    low = text.lower()
    pos = min((low.find(t) for t in terms if t in low), default=0)
    start = max(0, pos - width // 3)
    s = text[start:start + width].replace("\n", " ").strip()
    return ("…" if start else "") + s + ("…" if start + width < len(text) else "")


@dataclass
class Hit:
    type: str  # memory | document
    id: str
    title: str
    snippet: str
    score: float
    meta: dict[str, Any]


def keyword_search(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, query: str, limit: int = 20,
                   include_documents: bool = True) -> list[Hit]:
    terms = list(dict.fromkeys(tokens(query)))[:20]
    if not terms:
        return []
    hits: list[Hit] = []
    for m in db.scalars(visible_memories(workspace_id, user_id)):
        body = m.content.lower()
        score = sum(body.count(t) for t in terms)
        if score:
            hits.append(Hit("memory", str(m.id), f"{m.kind} · {m.scope.replace('_', ' ')}", _snippet(m.content, terms),
                            score * (0.5 + m.confidence / 2), {"private": m.user_id is not None, "source": m.source_type}))
    if include_documents:
        for d in db.scalars(visible_documents(workspace_id)):
            body = (d.text_content or "").lower()
            title = d.title.lower()
            score = sum(body.count(t) for t in terms) + 5 * sum(title.count(t) for t in terms)
            if score:
                hits.append(Hit("document", str(d.id), d.title, _snippet(d.text_content or d.title, terms), float(score),
                                {"status": d.status, "mime_type": d.mime_type}))
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:limit]


def purge_expired(db: Session) -> int:
    res = db.execute(delete(Memory).where(Memory.expires_at.is_not(None), Memory.expires_at <= utcnow()))
    return res.rowcount or 0


# ----------------------------------------------------------------- semantic search

log = logging.getLogger("nexus.knowledge")
CHUNK_CHARS, CHUNK_OVERLAP = 1200, 200
SearchMode = Literal["auto", "keyword", "semantic"]


class SemanticUnavailable(AppError):
    status_code, code = 503, "semantic_search_unavailable"


def chunk_text(text: str) -> list[str]:
    """Passages of about CHUNK_CHARS characters, overlapping, split on whitespace where possible."""
    text = (text or "").strip()
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            cut = text.rfind(" ", start + CHUNK_CHARS // 2, end)
            end = cut if cut > start else end
        out.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return [c for c in out if c]


def index_document(db: Session, d: KnowledgeDocument) -> int:
    """(Re)build a document's passages. Embeddings are added later by the worker."""
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == d.id))
    chunks = chunk_text(f"{d.title}\n\n{d.text_content or ''}")
    for i, c in enumerate(chunks):
        db.add(KnowledgeChunk(workspace_id=d.workspace_id, document_id=d.id, idx=i, text=c))
    return len(chunks)


def embed_pending(db: Session, *, limit: int | None = None) -> int:
    """Embed memories and passages that have no vector from the current model. Returns how many."""
    from nexus.ai import embeddings
    from nexus.core.config import get_settings

    model = embeddings.model_id()
    if model is None:
        return 0
    batch = limit or get_settings().embedding_batch_size
    mems = list(db.scalars(select(Memory).where(or_(Memory.embedding_model.is_(None), Memory.embedding_model != model))
                           .limit(batch)))
    chunks = list(db.scalars(select(KnowledgeChunk).where(or_(KnowledgeChunk.embedding_model.is_(None),
                                                              KnowledgeChunk.embedding_model != model))
                             .limit(max(0, batch - len(mems)))))
    items: list[Any] = [*mems, *chunks]
    if not items:
        return 0
    vectors = embeddings.embed([m.content if isinstance(m, Memory) else m.text for m in items])
    for item, vec in zip(items, vectors, strict=True):
        item.embedding, item.embedding_model = vec, model
    return len(items)


def _semantic(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, query: str, limit: int,
              include_documents: bool) -> list[Hit]:
    from nexus.ai import embeddings
    from nexus.core.config import get_settings

    model = embeddings.model_id()
    if model is None:
        raise SemanticUnavailable("Semantic search is not configured on this server")
    try:
        [qv] = embeddings.embed([query], timeout=10.0)
    except embeddings.EmbeddingsUnavailable as exc:
        raise SemanticUnavailable(str(exc)) from exc
    cap = get_settings().semantic_search_max_items
    terms = list(dict.fromkeys(tokens(query)))[:20]
    hits: list[Hit] = []
    mem_q = visible_memories(workspace_id, user_id).where(Memory.embedding_model == model).limit(cap)
    for m in db.scalars(mem_q):
        sim = embeddings.cosine(qv, m.embedding or [])
        hits.append(Hit("memory", str(m.id), f"{m.kind} · {m.scope.replace('_', ' ')}", _snippet(m.content, terms),
                        sim, {"private": m.user_id is not None, "source": m.source_type, "similarity": round(sim, 4)}))
    if include_documents:
        visible = visible_documents(workspace_id).with_only_columns(KnowledgeDocument.id).scalar_subquery()
        best: dict[uuid.UUID, tuple[float, KnowledgeChunk]] = {}
        chunk_q = (select(KnowledgeChunk).where(KnowledgeChunk.workspace_id == workspace_id,
                                                KnowledgeChunk.embedding_model == model,
                                                KnowledgeChunk.document_id.in_(visible)).limit(cap))
        for c in db.scalars(chunk_q):
            sim = embeddings.cosine(qv, c.embedding or [])
            if c.document_id not in best or sim > best[c.document_id][0]:
                best[c.document_id] = (sim, c)
        for doc_id, (sim, c) in best.items():
            d = db.get(KnowledgeDocument, doc_id)
            if d is not None:
                hits.append(Hit("document", str(d.id), d.title, c.text[:220] + ("…" if len(c.text) > 220 else ""),
                                sim, {"status": d.status, "mime_type": d.mime_type, "similarity": round(sim, 4),
                                      "passage": c.idx}))
    floor = get_settings().semantic_min_similarity  # below this, "closest" isn't "related"
    hits = [h for h in hits if h.score >= floor]
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:limit]


def search(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, query: str, limit: int = 20,
           include_documents: bool = True, mode: SearchMode = "auto") -> list[Hit]:
    """Search memories and documents. Each hit's meta says how it matched ("keyword", "semantic")."""
    return search_with_mode(db, workspace_id=workspace_id, user_id=user_id, query=query, limit=limit,
                            include_documents=include_documents, mode=mode)[0]


def search_with_mode(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, query: str, limit: int = 20,
                     include_documents: bool = True, mode: SearchMode = "auto") -> tuple[list[Hit], str, str | None]:
    """(hits, mode actually used, note). `semantic` raises when unavailable; `auto` falls back."""
    from nexus.ai import embeddings

    kw = dict(workspace_id=workspace_id, user_id=user_id, query=query, include_documents=include_documents)
    if mode == "keyword" or (mode == "auto" and not embeddings.configured()):
        hits = keyword_search(db, limit=limit, **kw)
        for h in hits:
            h.meta["matched"] = ["keyword"]
        return hits, "keyword", None
    try:
        semantic = _semantic(db, limit=max(limit * 2, 20), **kw)
    except SemanticUnavailable as exc:
        if mode == "semantic":
            raise
        log.warning("semantic_search_fallback", extra={"reason": str(exc)})
        hits = keyword_search(db, limit=limit, **kw)
        for h in hits:
            h.meta["matched"] = ["keyword"]
        return hits, "keyword", f"Semantic search unavailable, showing keyword matches: {exc.message}"
    if mode == "semantic":
        for h in semantic:
            h.meta["matched"] = ["semantic"]
        return semantic[:limit], "semantic", None
    keyword = keyword_search(db, limit=max(limit * 2, 20), **kw)
    # Reciprocal rank fusion: robust to the two scores being on different scales.
    fused: dict[tuple[str, str], tuple[float, Hit, list[str]]] = {}
    for source, ranked in (("keyword", keyword), ("semantic", semantic)):
        for rank, h in enumerate(ranked):
            key = (h.type, h.id)
            score, best, matched = fused.get(key, (0.0, h, []))
            fused[key] = (score + 1.0 / (60 + rank), best, [*matched, source])  # keep the first snippet
    out = []
    for score, h, matched in sorted(fused.values(), key=lambda x: x[0], reverse=True)[:limit]:
        h.meta = {**h.meta, "matched": matched}
        h.score = round(score, 6)
        out.append(h)
    return out, "hybrid", None


def index_missing_documents(db: Session, *, limit: int = 20) -> int:
    """Documents saved before passages existed (or by older code) get them now."""
    has = select(KnowledgeChunk.document_id).where(KnowledgeChunk.document_id == KnowledgeDocument.id).exists()
    docs = list(db.scalars(select(KnowledgeDocument).where(~has, KnowledgeDocument.text_content.is_not(None))
                           .limit(limit)))
    for d in docs:
        index_document(db, d)
    return len(docs)
