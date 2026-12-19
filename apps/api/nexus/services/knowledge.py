"""Memory and knowledge: storage rules, visibility, secret guard and keyword search.

Visibility: a memory with user_id=NULL is shared with the workspace; a memory with a user_id is
private to that user. Knowledge documents are workspace-wide. Every query is workspace-scoped and
filters out expired items *before* ranking.

Search is keyword-based in this release (token overlap with title boost). Semantic retrieval with
pgvector embeddings is planned for the production phase; the `embedding` column is reserved.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from nexus.core.errors import AppError
from nexus.db.base import utcnow
from nexus.models import KnowledgeDocument, Memory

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


def search(db: Session, *, workspace_id: uuid.UUID, user_id: uuid.UUID, query: str, limit: int = 20,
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
