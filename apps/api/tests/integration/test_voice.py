"""Voice sessions, retention, the WebSocket safety gate and server speech adapters."""

import base64
import json

import httpx
import pytest
from sqlalchemy import select

from nexus.db.session import SessionLocal
from nexus.models import Approval, AuditLog
from tests.conftest import CSRF, STRONG_PW, bearer


def _session(client, tok, **over):
    r = client.post("/api/v1/voice/sessions", json={**over}, headers=bearer(tok))
    assert r.status_code == 201, r.text
    return r.json()


def _ticket(client, tok):
    return client.post("/api/v1/ws/ticket", headers=bearer(tok)).json()["ticket"]


def _say(ws, cid, text, confidence=0.95, voice=True):
    payload = {"type": "message", "conversation_id": cid, "content": text}
    if voice:
        payload["voice"] = {"confidence": confidence}
    ws.send_json(payload)
    assert ws.receive_json()["type"] == "ack"
    deltas = []
    while True:
        m = ws.receive_json()
        if m["type"] == "delta":
            deltas.append(m["text"])
        elif m["type"] == "done":
            return m, deltas
        else:
            pytest.fail(m)


def test_session_lifecycle_and_history(client, owner):
    tok = owner["access_token"]
    vs = _session(client, tok, mode="push_to_talk")
    assert vs["status"] == "active" and vs["audio_retention"] == "none" and vs["conversation_id"]
    assert client.get("/api/v1/voice/sessions", headers=bearer(tok)).json()["total"] == 1
    r = client.patch(f"/api/v1/voice/sessions/{vs['id']}", json={"mode": "hands_free", "voice": "Samantha"}, headers=bearer(tok))
    assert r.json()["mode"] == "hands_free"
    ended = client.post(f"/api/v1/voice/sessions/{vs['id']}/end", headers=bearer(tok)).json()
    assert ended["status"] == "ended" and ended["ended_at"]
    assert client.post(f"/api/v1/voice/sessions/{vs['id']}/end", headers=bearer(tok)).status_code == 409


def test_server_providers_report_not_configured(client, owner):
    tok = owner["access_token"]
    prov = client.get("/api/v1/voice/providers", headers=bearer(tok)).json()
    assert {p["name"]: p["available"] for p in prov["stt"]} == {"browser": "client", "openai_compatible": False}
    r = client.post("/api/v1/voice/sessions", json={"stt_provider": "openai_compatible"}, headers=bearer(tok))
    assert r.status_code == 503
    r = client.post("/api/v1/voice/tts", json={"text": "hi"}, headers=bearer(tok))
    assert r.status_code == 503 and r.json()["error"]["code"] == "provider_not_configured"


def test_spoken_sensitive_request_is_read_back_and_never_reaches_the_model(client, owner, fake_llm):
    tok = owner["access_token"]
    vs = _session(client, tok)
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        done, deltas = _say(ws, vs["conversation_id"], "pay $500 to bob@example.com on 2027-01-03")
    assert done["gated"] is True and deltas == []
    reply = done["message"]
    assert reply["agent_name"] == "voice_safety" and reply["meta"]["suggest_goal"] is True
    assert "$500" in reply["content"] and "bob@example.com" in reply["content"] and "approval" in reply["content"]
    assert fake_llm.requests == []  # the model never saw it


def test_voice_cannot_approve_a_pending_action(client, owner, fake_llm):
    tok = owner["access_token"]
    vs = _session(client, tok)
    db = SessionLocal()
    from nexus.models import User

    u = db.scalar(select(User))
    from nexus.db.base import utcnow
    from datetime import timedelta

    db.add(Approval(workspace_id=u.workspace_id, tool_name="send_email", action_summary="Send", payload={}, payload_hash="a" * 64,
                    risk_tier="T2", requested_by_agent="communications", expires_at=utcnow() + timedelta(hours=1)))
    db.commit()
    db.close()
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        done, _ = _say(ws, vs["conversation_id"], "yes, approve it now", confidence=0.99)
    assert "can't approve" in done["message"]["content"]
    db = SessionLocal()
    assert db.scalar(select(Approval)).status == "pending"
    assert db.scalar(select(AuditLog).where(AuditLog.action == "voice.approval_attempt")).outcome == "denied"
    db.close()
    assert fake_llm.requests == []


def test_ambiguous_and_low_confidence_turns_ask_for_clarification(client, owner, fake_llm):
    tok = owner["access_token"]
    vs = _session(client, tok)
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        done, _ = _say(ws, vs["conversation_id"], "send fifteen dollars to John")
        assert "15 or 50" in done["message"]["content"] and "exact address" in done["message"]["content"]
        done, _ = _say(ws, vs["conversation_id"], "summarise my week", confidence=0.2)
        assert "not sure I heard" in done["message"]["content"]
    assert fake_llm.requests == []


def test_clear_voice_question_streams_from_the_model_and_records_confidence(client, owner, fake_llm):
    tok = owner["access_token"]
    vs = _session(client, tok)
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        done, deltas = _say(ws, vs["conversation_id"], "what is on my plate today", confidence=0.93)
        assert "gated" not in done and len(deltas) > 1
        done, _ = _say(ws, vs["conversation_id"], "and tomorrow?", voice=False)  # typed fallback in the same session
    detail = client.get(f"/api/v1/voice/sessions/{vs['id']}", headers=bearer(tok)).json()
    users = [m for m in detail["messages"] if m["role"] == "user"]
    assert users[0]["meta"]["voice"]["confidence"] == 0.93 and users[0]["meta"]["voice"]["intent"] == "query"
    assert "voice" not in users[1]["meta"]


def test_voice_turn_requires_an_active_own_session(client, owner, fake_llm):
    tok = owner["access_token"]
    vs = _session(client, tok)
    client.post(f"/api/v1/voice/sessions/{vs['id']}/end", headers=bearer(tok))
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        ws.send_json({"type": "message", "conversation_id": vs["conversation_id"], "content": "hi", "voice": {"confidence": 0.9}})
        assert ws.receive_json()["code"] == "voice_session_inactive"


def test_transcript_retention_none_deletes_on_end(client, owner, fake_llm):
    tok = owner["access_token"]
    vs = _session(client, tok, transcript_retention="none")
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        _say(ws, vs["conversation_id"], "hello there")
    assert len(client.get(f"/api/v1/voice/sessions/{vs['id']}", headers=bearer(tok)).json()["messages"]) == 2
    client.post(f"/api/v1/voice/sessions/{vs['id']}/end", headers=bearer(tok))
    assert client.get(f"/api/v1/voice/sessions/{vs['id']}", headers=bearer(tok)).json()["messages"] == []


def test_transcript_30d_retention_is_purged_by_worker(client, owner, fake_llm, worker):
    tok = owner["access_token"]
    vs = _session(client, tok, transcript_retention="30d")
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        _say(ws, vs["conversation_id"], "hello there")
    client.post(f"/api/v1/voice/sessions/{vs['id']}/end", headers=bearer(tok))
    db = SessionLocal()
    from nexus.models import VoiceSession

    row = db.scalar(select(VoiceSession))
    assert row.meta["purge_after"]
    row.meta = {**row.meta, "purge_after": "2000-01-01T00:00:00+00:00"}
    db.commit()
    db.close()
    worker.run_until_idle()
    assert client.get(f"/api/v1/voice/sessions/{vs['id']}", headers=bearer(tok)).json()["messages"] == []


def test_manual_transcript_delete_and_isolation(client, owner, fake_llm):
    tok = owner["access_token"]
    vs = _session(client, tok)
    client.post("/api/v1/users", json={"email": "op@example.com", "display_name": "op", "password": STRONG_PW,
                                       "role": "operator"}, headers=bearer(tok))
    other = client.post("/api/v1/auth/login", json={"email": "op@example.com", "password": STRONG_PW}, headers=CSRF).json()["access_token"]
    client.cookies.clear()
    assert client.get(f"/api/v1/voice/sessions/{vs['id']}", headers=bearer(other)).status_code == 404
    assert client.delete(f"/api/v1/voice/sessions/{vs['id']}/transcript", headers=bearer(other)).status_code == 404
    assert client.delete(f"/api/v1/voice/sessions/{vs['id']}/transcript", headers=bearer(tok)).json() == {"deleted": 0}


def test_server_stt_and_tts_adapters():
    from nexus.voice.providers import OpenAICompatibleSTT, OpenAICompatibleTTS

    def handler(request: httpx.Request):
        if request.url.path.endswith("/audio/transcriptions"):
            assert b'name="model"' in request.content and b"whisper-1" in request.content
            assert b'filename="speech.webm"' in request.content
            return httpx.Response(200, json={"text": " hello nexus ", "language": "en"})
        body = json.loads(request.content)
        assert body == {"model": "tts-1", "input": "Hi", "voice": "nova", "response_format": "mp3"}
        return httpx.Response(200, content=b"ID3fakeaudio", headers={"content-type": "audio/mpeg"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    stt = OpenAICompatibleSTT("https://x/v1", "k", "whisper-1", http=http)
    assert stt.transcribe(b"\x1aE\xdf\xa3", "audio/webm").text == "hello nexus"
    tts = OpenAICompatibleTTS("https://x/v1", "k", "tts-1", "alloy", http=http)
    assert tts.synthesize("Hi", "nova") == (b"ID3fakeaudio", "audio/mpeg")


def test_stt_endpoint_validates_audio(client, owner, monkeypatch):
    from nexus.voice import providers

    class FakeSTT:
        name = "fake"

        def transcribe(self, audio, mime, language=None):
            return providers.Transcript(text=f"{len(audio)} bytes")

    monkeypatch.setattr(providers, "get_stt", lambda s=None: FakeSTT())
    tok = owner["access_token"]
    ok = client.post("/api/v1/voice/stt", json={"audio_base64": base64.b64encode(b"x" * 20).decode(), "mime_type": "audio/webm"},
                     headers=bearer(tok))
    assert ok.json()["text"] == "20 bytes"
    bad = client.post("/api/v1/voice/stt", json={"audio_base64": "not base64!!", "mime_type": "audio/webm"}, headers=bearer(tok))
    assert bad.status_code == 422
    wrong_type = client.post("/api/v1/voice/stt", json={"audio_base64": "AAAAAAAA", "mime_type": "text/html"}, headers=bearer(tok))
    assert wrong_type.status_code == 422


def test_starting_a_session_ends_the_previous_abandoned_one(client, owner, fake_llm):
    tok = owner["access_token"]
    first = _session(client, tok, transcript_retention="none")
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        _say(ws, first["conversation_id"], "hello there")
    second = _session(client, tok)
    old = client.get(f"/api/v1/voice/sessions/{first['id']}", headers=bearer(tok)).json()
    assert old["status"] == "ended" and old["meta"]["ended_reason"] == "superseded"
    assert old["messages"] == []  # its "delete at end" retention was applied
    assert client.get(f"/api/v1/voice/sessions/{second['id']}", headers=bearer(tok)).json()["status"] == "active"
