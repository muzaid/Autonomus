"""Text embeddings for semantic search, through any OpenAI-compatible `POST {base}/embeddings`.

Off unless NEXUS_EMBEDDING_MODEL is set. Nothing is ever faked: when the service is unavailable,
search says so and falls back to keyword matching.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import httpx

from nexus.core.config import get_settings


class EmbeddingsUnavailable(RuntimeError):
    pass


def _default_client(**kwargs: Any) -> httpx.Client:
    return httpx.Client(**kwargs)


client_factory: Callable[..., httpx.Client] = _default_client  # tests substitute a mock transport


def configured() -> bool:
    s = get_settings()
    return bool(s.embedding_model and (s.embedding_base_url or s.openai_base_url))


def model_id() -> str | None:
    """What stored vectors are tagged with; a change of model or service means re-embedding."""
    s = get_settings()
    if not configured():
        return None
    return f"{s.embedding_model}@{(s.embedding_base_url or s.openai_base_url or '').rstrip('/')}"[:120]


def embed(texts: list[str], *, timeout: float = 20.0) -> list[list[float]]:
    """Unit-length vectors, one per text, in order."""
    if not configured():
        raise EmbeddingsUnavailable("Semantic search is not configured (set NEXUS_EMBEDDING_MODEL)")
    if not texts:
        return []
    s = get_settings()
    base = (s.embedding_base_url or s.openai_base_url or "").rstrip("/")
    key = s.embedding_api_key or s.openai_api_key
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with client_factory(timeout=timeout, follow_redirects=False) as c:
            r = c.post(f"{base}/embeddings", json={"model": s.embedding_model, "input": texts}, headers=headers)
    except httpx.HTTPError as exc:
        raise EmbeddingsUnavailable(f"Could not reach the embeddings service ({type(exc).__name__})") from exc
    if r.status_code != 200:
        raise EmbeddingsUnavailable(f"The embeddings service returned HTTP {r.status_code}")
    try:
        data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
        vectors = [[float(x) for x in d["embedding"]] for d in data]
    except (ValueError, KeyError, TypeError) as exc:
        raise EmbeddingsUnavailable("The embeddings service answered in an unexpected format") from exc
    if len(vectors) != len(texts) or any(not v for v in vectors) or len({len(v) for v in vectors}) != 1:
        raise EmbeddingsUnavailable("The embeddings service returned the wrong number or size of vectors")
    return [normalize(v) for v in vectors]


def normalize(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n else v


def cosine(a: list[float], b: list[float]) -> float:
    """Both inputs are unit length, so the dot product is the cosine similarity."""
    if len(a) != len(b):
        return 0.0
    return sum(map(float.__mul__, a, b))
