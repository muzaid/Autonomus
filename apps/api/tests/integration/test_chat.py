import pytest
from starlette.websockets import WebSocketDisconnect

from tests.conftest import CSRF, STRONG_PW, bearer


def _conv(client, tok):
    r = client.post("/api/v1/conversations", json={}, headers=bearer(tok))
    assert r.status_code == 201
    return r.json()["id"]


def test_conversation_persists_messages(client, owner, fake_llm):
    tok = owner["access_token"]
    cid = _conv(client, tok)
    r = client.post(f"/api/v1/conversations/{cid}/messages", json={"content": "Hello NEXUS"}, headers=bearer(tok))
    assert r.status_code == 201
    user_msg, reply = r.json()
    assert reply["content"] == "Echo: Hello NEXUS" and reply["meta"]["provider"] == "fake"
    client.post(f"/api/v1/conversations/{cid}/messages", json={"content": "Second"}, headers=bearer(tok))
    msgs = client.get(f"/api/v1/conversations/{cid}/messages", headers=bearer(tok)).json()
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    # The model received the whole history, oldest first.
    assert [m.content for m in fake_llm.requests[-1].messages] == ["Hello NEXUS", "Echo: Hello NEXUS", "Second"]
    convs = client.get("/api/v1/conversations", headers=bearer(tok)).json()
    assert convs["items"][0]["title"] == "Hello NEXUS"


def test_chat_without_provider_returns_clear_503_and_keeps_user_message(client, owner):
    tok = owner["access_token"]
    cid = _conv(client, tok)
    r = client.post(f"/api/v1/conversations/{cid}/messages", json={"content": "hi"}, headers=bearer(tok))
    assert r.status_code == 503 and r.json()["error"]["code"] == "provider_not_configured"
    msgs = client.get(f"/api/v1/conversations/{cid}/messages", headers=bearer(tok)).json()
    assert [m["role"] for m in msgs] == ["user"]


def test_conversations_are_private_to_their_owner(client, owner, fake_llm):
    cid = _conv(client, owner["access_token"])
    client.post("/api/v1/users", json={"email": "op@example.com", "display_name": "op", "password": STRONG_PW,
                                       "role": "operator"}, headers=bearer(owner["access_token"]))
    tok = client.post("/api/v1/auth/login", json={"email": "op@example.com", "password": STRONG_PW}, headers=CSRF).json()["access_token"]
    client.cookies.clear()
    assert client.get(f"/api/v1/conversations/{cid}/messages", headers=bearer(tok)).status_code == 404
    assert client.post(f"/api/v1/conversations/{cid}/messages", json={"content": "x"}, headers=bearer(tok)).status_code == 404


def _ticket(client, tok):
    return client.post("/api/v1/ws/ticket", headers=bearer(tok)).json()["ticket"]


def test_websocket_chat_streams_and_persists(client, owner, fake_llm):
    tok = owner["access_token"]
    cid = _conv(client, tok)
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, tok)}") as ws:
        ws.send_json({"type": "message", "conversation_id": cid, "content": "stream please"})
        assert ws.receive_json()["type"] == "ack"
        deltas, done = [], None
        while done is None:
            m = ws.receive_json()
            if m["type"] == "delta":
                deltas.append(m["text"])
            elif m["type"] == "done":
                done = m
            else:
                pytest.fail(f"unexpected {m}")
        assert len(deltas) >= 2 and "".join(deltas).strip() == "Echo: stream please"
        assert done["message"]["role"] == "assistant"
    msgs = client.get(f"/api/v1/conversations/{cid}/messages", headers=bearer(tok)).json()
    assert [m["content"] for m in msgs] == ["stream please", "Echo: stream please"]


def test_websocket_ticket_is_single_use_and_required(client, owner, fake_llm):
    tok = owner["access_token"]
    ticket = _ticket(client, tok)
    with client.websocket_connect(f"/api/v1/ws/chat?ticket={ticket}"):
        pass
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/api/v1/ws/chat?ticket={ticket}") as ws:
            ws.receive_json()
    assert exc.value.code == 4401
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v1/ws/chat?ticket=forged") as ws:
            ws.receive_json()


def test_websocket_rejects_foreign_origin(client, owner):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/api/v1/ws/chat?ticket={_ticket(client, owner['access_token'])}",
                                      headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    assert exc.value.code == 4403


def test_websocket_ticket_dies_with_session(client, owner):
    tok = owner["access_token"]
    ticket = _ticket(client, tok)
    client.post("/api/v1/auth/logout", headers=bearer(tok))
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/api/v1/ws/chat?ticket={ticket}") as ws:
            ws.receive_json()
    assert exc.value.code == 4401


def test_event_feed_streams_task_updates(client, owner, fake_llm, worker):
    tok = owner["access_token"]
    with client.websocket_connect(f"/api/v1/ws/events?ticket={_ticket(client, tok)}") as ws:
        first = ws.receive_json()
        assert first["type"] == "agent_status" and first["agents"]["research"] == "idle"
        client.post("/api/v1/goals", json={"title": "t", "objective": "o"}, headers=bearer(tok))
        worker.run_until_idle()
        seen = []
        while not any(e.get("to_status") == "completed" for e in seen):
            m = ws.receive_json()
            if m["type"] == "task_event":
                seen.append(m)
        assert seen[0]["event_type"] == "created" and seen[0]["agent"] == "orchestrator"
