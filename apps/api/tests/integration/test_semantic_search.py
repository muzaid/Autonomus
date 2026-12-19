"""Semantic memory search against a simulated OpenAI-compatible embeddings service.

The fake service maps words to "concept" dimensions (car/automobile/vehicle share one), so a
semantic match is one keyword search cannot find.
"""

from __future__ import annotations

import json
import zlib

import httpx
import pytest
from sqlalchemy import select

from nexus.ai import embeddings
from nexus.core.config import get_settings
from nexus.db.session import SessionLocal
from nexus.models import KnowledgeChunk, Memory
from nexus.services import knowledge as kb
from tests.conftest import bearer

CONCEPTS = [{"car", "automobile", "vehicle", "sedan"}, {"invoice", "bill", "payment", "billing"},
            {"holiday", "vacation", "leave", "pto"}]


def vector(text: str) -> list[float]:
    v = [0.0] * 16
    for w in kb.tokens(text):
        hit = [i for i, c in enumerate(CONCEPTS) if w in c]
        if hit:
            v[hit[0]] += 1.0
        else:
            v[3 + zlib.crc32(w.encode()) % 13] += 0.15  # other words: weak, spread-out signal
    return v


@pytest.fixture()
def embed_service(monkeypatch):
    state = {"calls": 0, "inputs": [], "down": False}

    def handler(r: httpx.Request) -> httpx.Response:
        if state["down"]:
            return httpx.Response(503, json={"error": "down"})
        body = json.loads(r.content)
        state["calls"] += 1
        state["inputs"].extend(body["input"])
        assert body["model"] == "fake-embed" and r.headers["Authorization"] == "Bearer emb-key"
        return httpx.Response(200, json={"data": [{"index": i, "embedding": vector(t)} for i, t in enumerate(body["input"])]})

    s = get_settings()
    monkeypatch.setattr(s, "embedding_model", "fake-embed")
    monkeypatch.setattr(s, "embedding_base_url", "https://embeddings.example/v1")
    monkeypatch.setattr(s, "embedding_api_key", "emb-key")
    monkeypatch.setattr(embeddings, "client_factory",
                        lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), **kw))
    return state


def _mem(client, tok, content, private=False):
    r = client.post("/api/v1/memory", json={"content": content, "scope": "long_term", "kind": "fact", "private": private},
                    headers=bearer(tok))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _search(client, tok, q, mode="auto"):
    return client.get("/api/v1/knowledge/search", params={"q": q, "mode": mode}, headers=bearer(tok)).json()


def test_chunking_overlaps_and_covers_everything():
    text = " ".join(f"word{i}" for i in range(800))
    chunks = kb.chunk_text(text)
    assert len(chunks) > 3 and all(len(c) <= kb.CHUNK_CHARS for c in chunks)
    assert chunks[0].split()[0] == "word0" and chunks[-1].split()[-1] == "word799"
    assert set(chunks[0].split()[-5:]) & set(chunks[1].split()[:40])  # consecutive passages overlap


def test_semantic_finds_synonyms_keyword_search_misses(client, owner, worker, embed_service):
    tok = owner["access_token"]
    car = _mem(client, tok, "The company automobile is serviced every March")
    _mem(client, tok, "Quarterly billing runs on the first Monday")
    client.post("/api/v1/knowledge/documents", headers=bearer(tok), json={
        "title": "Leave policy", "content": "Staff get 25 days of vacation each year.", "mime_type": "text/plain"})
    assert _search(client, tok, "car", mode="keyword")["results"] == []  # no shared word
    before = _search(client, tok, "car")
    assert before["mode"] == "hybrid" and before["results"] == []  # nothing embedded yet
    worker.embed_knowledge()
    with SessionLocal() as db:
        assert all(m.embedding_model == "fake-embed@https://embeddings.example/v1" for m in db.scalars(select(Memory)))
        assert db.scalar(select(KnowledgeChunk)).embedding is not None
    r = _search(client, tok, "car")
    assert r["mode"] == "hybrid" and r["results"][0]["id"] == car
    assert r["results"][0]["meta"]["matched"] == ["semantic"] and r["results"][0]["meta"]["similarity"] > 0.8
    doc = _search(client, tok, "holiday", mode="semantic")["results"]
    assert doc[0]["type"] == "document" and doc[0]["title"] == "Leave policy"
    both = _search(client, tok, "billing invoice")["results"][0]
    assert both["meta"]["matched"] == ["keyword", "semantic"]  # found both ways ranks first


def test_editing_a_memory_re_embeds_it_and_private_memories_stay_private(client, owner, worker, embed_service):
    from tests.security.test_tools_and_approvals import _user

    tok = owner["access_token"]
    mid = _mem(client, tok, "My vacation starts in July", private=True)
    worker.embed_knowledge()
    member = _user(client, tok, "m@example.com", "member")
    assert _search(client, member, "holiday", mode="semantic")["results"] == []  # owner's private memory
    assert _search(client, tok, "holiday", mode="semantic")["results"][0]["id"] == mid
    client.patch(f"/api/v1/memory/{mid}", json={"content": "My sedan needs new tyres"}, headers=bearer(tok))
    assert _search(client, tok, "holiday", mode="semantic")["results"] == []  # old vector discarded
    n = embed_service["calls"]
    worker.embed_knowledge()
    assert embed_service["calls"] == n + 1 and "My sedan needs new tyres" in embed_service["inputs"]
    assert _search(client, tok, "car", mode="semantic")["results"][0]["id"] == mid


def test_service_down_falls_back_to_keywords_and_says_so(client, owner, worker, embed_service):
    tok = owner["access_token"]
    _mem(client, tok, "Billing runs monthly")
    worker.embed_knowledge()
    embed_service["down"] = True
    r = _search(client, tok, "billing")
    assert r["mode"] == "keyword" and "Semantic search unavailable" in r["note"] and len(r["results"]) == 1
    strict = client.get("/api/v1/knowledge/search", params={"q": "billing", "mode": "semantic"}, headers=bearer(tok))
    assert strict.status_code == 503 and strict.json()["error"]["code"] == "semantic_search_unavailable"


def test_not_configured_means_keyword_only_and_nothing_is_sent(client, owner, worker, monkeypatch):
    sent = []
    monkeypatch.setattr(embeddings, "client_factory", lambda **kw: sent.append(kw) or httpx.Client(**kw))
    tok = owner["access_token"]
    _mem(client, tok, "Billing runs monthly")
    worker.embed_knowledge()
    r = _search(client, tok, "billing")
    assert r["mode"] == "keyword" and r["semantic_available"] is False and sent == []


def test_agents_search_knowledge_tool_uses_semantic_matches(client, owner, worker, embed_service):
    from tests.fakes import kind_of
    from tests.security.test_tools_and_approvals import _goal, scripted

    tok = owner["access_token"]
    _mem(client, tok, "The company automobile is serviced every March")
    worker.embed_knowledge()
    fake = scripted("research", [("search_knowledge", {"query": "car maintenance"})])
    _goal(client, tok)
    worker.run_until_idle()
    msg = [r for r in fake.requests if kind_of(r) == "execute"][-1].messages[-1].content
    assert "automobile is serviced" in msg
