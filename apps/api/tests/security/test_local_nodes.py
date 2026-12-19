"""Local nodes: pairing, signed requests, signed leased jobs, path sandbox, revocation and replay.

These tests drive the real device agent (apps/local-node) against the API through the TestClient,
so both halves of the protocol are exercised together.
"""

import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from nexus.db.base import utcnow
from nexus.db.session import SessionLocal
from nexus.models import AuditLog, JobLease, LocalNode, ToolExecution
from nexus_node import crypto
from nexus_node.agent import DeviceBlocked, JobRejected, NodeAgent, ServerRefused
from tests.conftest import STRONG_PW, bearer
from tests.security.test_tools_and_approvals import _goal, _step, _user, scripted

API = "/api/v1/local-nodes"


@pytest.fixture(autouse=True)
def _reset_provider():
    from nexus.ai.providers import set_provider_factory

    yield
    set_provider_factory(None)


@pytest.fixture()
def shared(tmp_path):
    root = tmp_path / "shared"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "plan.txt").write_text("Ship the beta on Friday.", encoding="utf-8")
    (tmp_path / "private.txt").write_text("not for agents", encoding="utf-8")
    return root


def _device(client, tmp_path, shared, *, writable=False, caps=("fs.list", "fs.read", "fs.write", "code.run")):
    agent = NodeAgent(str(tmp_path / f"home-{uuid.uuid4().hex[:6]}"), http=client, check_docker=False)
    agent.config["roots"] = [{"name": "docs", "path": str(shared), "writable": writable}]
    agent.config["capabilities"] = list(caps)
    return agent


def _pair(client, tok, agent, name="Laptop"):
    r = client.post(API, json={"name": name}, headers=bearer(tok))
    assert r.status_code == 201, r.text
    code = r.json()["pairing_code"]
    data = agent.pair("http://testserver", code)
    return data, code


def _approve(client, tok, agent, data, caps=("fs.list", "fs.read"), writable=False):
    body = {"fingerprint": data["fingerprint"], "capabilities": list(caps),
            "roots": [{"name": "docs", "writable": writable}], "password": STRONG_PW}
    r = client.post(f"{API}/{data['node_id']}/approve", json=body, headers=bearer(tok))
    assert r.status_code == 200, r.text
    return r.json()


def _active(client, tok, tmp_path, shared, **kw):
    agent = _device(client, tmp_path, shared, writable=kw.get("writable", False))
    data, _ = _pair(client, tok, agent)
    _approve(client, tok, agent, data, caps=kw.get("caps", ("fs.list", "fs.read")), writable=kw.get("writable", False))
    agent.heartbeat()
    return agent, data


def _actions():
    db = SessionLocal()
    out = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.created_at))]
    db.close()
    return out


def _jobs():
    db = SessionLocal()
    out = list(db.scalars(select(JobLease).order_by(JobLease.created_at)))
    db.close()
    return out


# ---------------------------------------------------------------- pairing

def test_pairing_needs_a_one_time_code_proof_of_key_and_admin_confirmation(client, owner, tmp_path, shared):
    tok = owner["access_token"]
    agent = _device(client, tmp_path, shared)
    bad = client.post(f"{API}/register", json={"code": "AAAA-BBBB-CCCC", "public_key": "A" * 44, "proof": "A" * 88})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "pairing_invalid"

    data, code = _pair(client, tok, agent)
    assert data["status"] == "pending" and data["fingerprint"].count(":") == 7
    # The code is single use.
    again = _device(client, tmp_path, shared)
    with pytest.raises(RuntimeError, match="invalid, already used or expired"):
        again.pair("http://testserver", code)
    # A pending device gets no work and is not trusted yet.
    assert agent.heartbeat()["status"] == "pending"
    assert agent.poll_once() is None

    url = f"{API}/{data['node_id']}/approve"
    good = {"fingerprint": data["fingerprint"], "capabilities": ["fs.read"], "roots": [{"name": "docs"}],
            "password": STRONG_PW}
    assert client.post(url, json={**good, "fingerprint": "0000:" * 7 + "0000"}, headers=bearer(tok)).json()["error"][
        "code"] == "fingerprint_mismatch"
    assert client.post(url, json={**good, "password": "wrong"}, headers=bearer(tok)).status_code == 401
    assert client.post(url, json={**good, "roots": [{"name": "elsewhere"}]}, headers=bearer(tok)).json()["error"][
        "code"] == "root_not_offered"
    assert client.post(url, json={**good, "roots": [{"name": "docs", "writable": True}]},
                       headers=bearer(tok)).json()["error"]["code"] == "root_read_only"
    node = client.post(url, json=good, headers=bearer(tok)).json()
    assert node["status"] == "active" and node["capabilities"] == ["fs.read"]
    assert node["allowed_paths"] == [{"name": "docs", "path": str(shared.resolve()), "writable": False}]
    assert agent.heartbeat()["granted"]["capabilities"] == ["fs.read"]
    assert {"node.pairing_created", "node.registered", "node.approved"} <= set(_actions())


def test_only_node_managers_can_pair_or_change_nodes(client, owner, tmp_path, shared):
    tok = owner["access_token"]
    op = _user(client, tok, "op@example.com", "operator")
    assert client.post(API, json={"name": "x"}, headers=bearer(op)).status_code == 403
    assert client.get(API, headers=bearer(op)).status_code == 200  # operators may view
    agent, data = _active(client, tok, tmp_path, shared)
    assert client.post(f"{API}/{data['node_id']}/revoke", headers=bearer(op)).status_code == 403
    assert client.get(f"{API}/{uuid.uuid4()}", headers=bearer(tok)).status_code == 404


# ---------------------------------------------------------------- signed requests

def _raw(agent, endpoint, body: bytes, *, ts=None, nonce=None, sign_body=None):
    key = crypto.load_key(agent.key_path)
    path = f"{API}{endpoint}"
    ts = ts or datetime.now(UTC).isoformat()
    nonce = nonce or secrets.token_urlsafe(24)
    sig = crypto.sign(key, crypto.request_message("POST", path, ts, nonce, sign_body if sign_body is not None else body))
    return path, body, {"Content-Type": "application/json", "X-Nexus-Node": agent.config["node_id"],
                        "X-Nexus-Timestamp": ts, "X-Nexus-Nonce": nonce, "X-Nexus-Signature": sig}


def test_device_requests_must_be_signed_fresh_and_unique(client, owner, tmp_path, shared):
    tok = owner["access_token"]
    agent, _ = _active(client, tok, tmp_path, shared)
    assert client.post(f"{API}/heartbeat", json={}).status_code == 401  # unsigned

    path, body, headers = _raw(agent, "/heartbeat", b"{}")
    assert client.post(path, content=body, headers=headers).status_code == 200
    replay = client.post(path, content=body, headers=headers)
    assert replay.status_code == 401 and replay.json()["error"]["code"] == "node_replay"

    path, _, headers = _raw(agent, "/heartbeat", b"{}")
    tampered = client.post(path, content=b'{"agent_version":"evil"}', headers=headers)
    assert tampered.status_code == 401 and tampered.json()["error"]["code"] == "node_auth"

    old = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    path, body, headers = _raw(agent, "/heartbeat", b"{}", ts=old)
    assert client.post(path, content=body, headers=headers).json()["error"]["code"] == "node_clock"

    # Another device's key cannot speak for this node.
    other = NodeAgent(str(tmp_path / "other"), http=client, check_docker=False)
    crypto.generate_key(other.key_path)
    other.config["node_id"] = agent.config["node_id"]
    path, body, headers = _raw(other, "/heartbeat", b"{}")
    assert client.post(path, content=body, headers=headers).status_code == 401
    assert {"node.replay_rejected", "node.signature_invalid"} <= set(_actions())


# ---------------------------------------------------------------- jobs end to end

def test_agent_reads_a_local_file_through_the_policy_gate_and_a_signed_lease(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, data = _active(client, tok, tmp_path, shared)
    fake = scripted("research", [("local_read_file", {"root": "docs", "path": "notes/plan.txt"})])
    gid = _goal(client, tok)
    worker.run_until_idle()
    _, step = _step(client, tok, gid)
    assert step["status"] == "awaiting_node"
    [job] = _jobs()
    assert job.status == "queued" and job.payload["grant"]["roots"][0]["name"] == "docs"
    assert "path" in job.payload["args"] and "private" not in json.dumps(job.payload)

    assert agent.poll_once() == "succeeded"
    worker.run_until_idle()
    g, step = _step(client, tok, gid)
    assert g["status"] == "verified"
    assert "Ship the beta on Friday." in fake.requests[-3].messages[-1].content  # the agent saw the file
    assert "untrusted" in fake.requests[-3].messages[-1].content  # ...wrapped as untrusted data
    [job] = _jobs()
    assert job.status == "succeeded" and job.receipt_signature
    detail = client.get(f"/api/v1/tasks/{step['id']}", headers=bearer(tok)).json()
    assert [c["status"] for c in detail["tool_calls"]] == ["succeeded"]
    acts = _actions()
    assert acts.index("node.job_dispatched") < acts.index("node.job_leased") < acts.index("tool.execute")
    jobs = client.get(f"{API}/jobs", headers=bearer(tok)).json()
    assert jobs["items"][0]["status"] == "succeeded" and jobs["items"][0]["has_receipt"]
    # The agent map shows the gateway -> local node lease edge.
    amap = client.get("/api/v1/agents/map", headers=bearer(tok)).json()
    assert any(e["kind"] == "leased_job" and e["target"] == f"node:{data['node_id']}" for e in amap["edges"])


def test_traversal_is_refused_by_the_server_before_any_job_exists(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    _active(client, tok, tmp_path, shared)
    fake = scripted("research", [("local_read_file", {"root": "docs", "path": "../private.txt"})])
    _goal(client, tok)
    worker.run_until_idle()
    assert _jobs() == []
    assert "Invalid arguments" in [r for r in fake.requests if r.messages[-1].role == "user"][2].messages[-1].content


def test_no_eligible_node_means_deny_not_wait(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    _active(client, tok, tmp_path, shared)  # read-only grant, no fs.write
    fake = scripted("operations", [("local_write_file", {"root": "docs", "path": "new.txt", "content": "x"}),
                                   ("local_read_file", {"root": "nowhere", "path": "a.txt"})])
    gid = _goal(client, tok)
    worker.run_until_idle()
    assert _jobs() == []
    texts = " ".join(r.messages[-1].content for r in fake.requests)
    assert "No active local node is granted fs.write" in texts and "folder 'nowhere'" in texts
    assert _step(client, tok, gid)[1]["status"] in ("completed", "verified")


def test_device_refuses_tampered_replayed_or_misaddressed_jobs(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, _ = _active(client, tok, tmp_path, shared)
    scripted("research", [("local_read_file", {"root": "docs", "path": "notes/plan.txt"})])
    _goal(client, tok)
    worker.run_until_idle()
    claim = agent._signed("/jobs/claim").json()
    job, sig = claim["job"], claim["signature"]

    tampered = {**job, "args": {**job["args"], "path": "../../etc/passwd"}}
    with pytest.raises(JobRejected, match="signature"):
        agent.verify_job(tampered, sig)
    widened = {**job, "grant": {**job["grant"], "roots": [{"name": "docs", "path": "C:/", "writable": True}]}}
    with pytest.raises(JobRejected, match="signature"):
        agent.verify_job(widened, sig)

    agent.verify_job(job, sig)  # genuine: accepted once...
    with pytest.raises(JobRejected, match="replay"):
        agent.verify_job(job, sig)  # ...and never again

    # A job signed by someone other than the pinned server key.
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    forged = {**job, "nonce": "fresh-nonce-1234567890"}
    with pytest.raises(JobRejected, match="signature"):
        agent.verify_job(forged, crypto.sign(Ed25519PrivateKey.generate(), crypto.canonical_json(forged).encode()))

    # Even a validly signed job is refused if this device no longer shares the folder.
    agent.config["roots"] = []
    from nexus.core import node_crypto

    moved = {**job, "nonce": "another-nonce-123456789"}
    with pytest.raises(JobRejected, match="not shared"):
        agent.verify_job(moved, node_crypto.sign_server(moved))


def test_invalid_receipt_is_rejected(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, _ = _active(client, tok, tmp_path, shared)
    scripted("research", [("local_read_file", {"root": "docs", "path": "notes/plan.txt"})])
    _goal(client, tok)
    worker.run_until_idle()
    job = agent._signed("/jobs/claim").json()["job"]
    receipt = {"job_id": job["job_id"], "nonce": job["nonce"], "payload_hash": crypto.payload_hash(job),
               "status": "succeeded", "result_hash": "0" * 64, "finished_at": "now"}
    key = crypto.load_key(agent.key_path)
    body = {"status": "succeeded", "result": {"path": "x", "content": "forged", "size": 6, "truncated": False,
                                              "sha256": "0"}, "error": None, "receipt": receipt,
            "receipt_signature": crypto.sign(key, crypto.canonical_json(receipt).encode())}
    with pytest.raises(ServerRefused) as exc:
        agent._signed(f"/jobs/{job['job_id']}/result", body)
    assert exc.value.code == "result_rejected"
    assert _jobs()[0].status == "leased"  # nothing was accepted


def test_revocation_cancels_leases_and_locks_the_device_out(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, data = _active(client, tok, tmp_path, shared)
    fake = scripted("research", [("local_read_file", {"root": "docs", "path": "notes/plan.txt"})])
    gid = _goal(client, tok)
    worker.run_until_idle()
    job = agent._signed("/jobs/claim").json()["job"]  # the device holds a lease...
    r = client.post(f"{API}/{data['node_id']}/revoke", json={"reason": "laptop stolen"}, headers=bearer(tok))
    assert r.json()["status"] == "revoked"
    assert _jobs()[0].status == "cancelled"
    # ...but can no longer deliver results or ask for anything.
    with pytest.raises(DeviceBlocked, match="revoked"):
        agent.submit(job, "succeeded", {"path": "notes/plan.txt", "content": "late", "size": 4, "truncated": False,
                                         "sha256": "0"}, None)
    with pytest.raises(DeviceBlocked):
        agent.heartbeat()
    worker.run_until_idle()
    texts = " ".join(r.messages[-1].content for r in fake.requests)
    assert "The node was revoked" in texts and "late" not in texts
    assert _step(client, tok, gid)[1]["status"] in ("completed", "verified")
    assert client.post(f"{API}/{data['node_id']}/resume", headers=bearer(tok)).status_code == 409  # permanent
    assert all(n["id"] != data["node_id"] for n in client.get(API, headers=bearer(tok)).json())


def test_quarantine_isolates_and_release_needs_reauthentication(client, owner, tmp_path, shared):
    tok = owner["access_token"]
    agent, data = _active(client, tok, tmp_path, shared)
    client.post(f"{API}/{data['node_id']}/quarantine", json={"reason": "odd behaviour"}, headers=bearer(tok))
    with pytest.raises(DeviceBlocked, match="quarantined"):
        agent.poll_once()
    url = f"{API}/{data['node_id']}/resume"
    assert client.post(url, json={}, headers=bearer(tok)).status_code == 401
    assert client.post(url, json={"password": STRONG_PW}, headers=bearer(tok)).json()["status"] == "active"
    assert agent.heartbeat()["status"] == "active"


def test_paused_node_gets_no_jobs_and_kill_switch_revokes_leases(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, data = _active(client, tok, tmp_path, shared)
    scripted("research", [("local_read_file", {"root": "docs", "path": "notes/plan.txt"})])
    _goal(client, tok)
    worker.run_until_idle()
    agent._signed("/jobs/claim")  # leased
    client.post("/api/v1/system/kill-switch", json={"active": True}, headers=bearer(tok))
    assert _jobs()[0].status == "cancelled" and "Kill switch" in _jobs()[0].error
    assert agent.poll_once() is None  # nothing is handed out while paused
    client.post("/api/v1/system/kill-switch", json={"active": False}, headers=bearer(tok))
    client.post(f"{API}/{data['node_id']}/pause", headers=bearer(tok))
    assert agent.heartbeat()["status"] == "paused" and agent.poll_once() is None


def test_expired_lease_fails_the_call_and_a_late_result_is_discarded(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, _ = _active(client, tok, tmp_path, shared)
    fake = scripted("research", [("local_read_file", {"root": "docs", "path": "notes/plan.txt"})])
    _goal(client, tok)
    worker.run_until_idle()
    job = agent._signed("/jobs/claim").json()["job"]
    db = SessionLocal()
    row = db.get(JobLease, uuid.UUID(job["job_id"]))
    row.lease_expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    db.close()
    worker.run_until_idle()  # the sweep expires the lease and the task continues without the result
    assert _jobs()[0].status == "expired"
    assert agent.submit(job, "succeeded", {"path": "p", "content": "late", "size": 4, "truncated": False,
                                           "sha256": "0"}, None) == {"refused": True, "code": "result_rejected"}
    assert "lease ran out" in " ".join(r.messages[-1].content for r in fake.requests)
    db = SessionLocal()
    assert db.scalar(select(ToolExecution)).status == "failed"
    db.close()


def test_write_is_create_only_and_code_run_needs_approval(client, owner, worker, tmp_path, shared, monkeypatch):
    tok = owner["access_token"]
    agent, data = _active(client, tok, tmp_path, shared, writable=True, caps=("fs.write",))
    scripted("operations", [("local_write_file", {"root": "docs", "path": "notes/summary.md", "content": "# Hi"}),
                            ("local_write_file", {"root": "docs", "path": "notes/plan.txt", "content": "overwrite!"})])
    _goal(client, tok)
    worker.run_until_idle()
    assert agent.poll_once() == "succeeded"
    worker.run_until_idle()
    assert agent.poll_once() == "failed"  # the device refuses to overwrite
    worker.run_until_idle()
    assert (shared / "notes" / "summary.md").read_text(encoding="utf-8") == "# Hi"
    assert (shared / "notes" / "plan.txt").read_text(encoding="utf-8") == "Ship the beta on Friday."
    assert "never overwrites" in _jobs()[1].error

    # code.run: T2, so a human approves the exact program first. Docker is replaced by a recorder here;
    # the real container flags are checked in apps/local-node/tests.
    ran = []
    monkeypatch.setattr("nexus_node.agent.run_python", lambda code, timeout: ran.append(code) or {
        "exit_code": 0, "stdout": "4\n", "stderr": "", "timed_out": False, "sandbox": "docker:test"})
    agent._docker = True
    agent.heartbeat()
    client.put(f"{API}/{data['node_id']}/scope", json={"capabilities": ["fs.write", "code.run"],
                                                       "roots": [{"name": "docs", "writable": True}]},
               headers=bearer(tok))  # widening without the password is refused
    assert "code.run" not in client.get(f"{API}/{data['node_id']}", headers=bearer(tok)).json()["capabilities"]
    client.put(f"{API}/{data['node_id']}/scope", json={"capabilities": ["fs.write", "code.run"],
                                                       "roots": [{"name": "docs", "writable": True}],
                                                       "password": STRONG_PW}, headers=bearer(tok))
    scripted("developer", [("local_run_code", {"code": "print(2+2)"})])
    gid = _goal(client, tok)
    worker.run_until_idle()
    assert agent.poll_once() is None and ran == []  # nothing runs before approval
    [ap] = client.get("/api/v1/approvals", params={"status": "pending"}, headers=bearer(tok)).json()["items"]
    assert ap["tool_name"] == "local_run_code" and ap["payload"]["args"]["code"] == "print(2+2)"
    client.post(f"/api/v1/approvals/{ap['id']}/approve", json={"payload_hash": ap["payload_hash"]}, headers=bearer(tok))
    worker.run_until_idle()
    assert _step(client, tok, gid)[1]["status"] == "awaiting_node"
    assert agent.poll_once() == "succeeded" and ran == ["print(2+2)"]
    worker.run_until_idle()
    assert _step(client, tok, gid)[1]["status"] in ("completed", "verified")


def test_narrowing_scope_cancels_queued_jobs(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, data = _active(client, tok, tmp_path, shared)
    scripted("research", [("local_list_files", {"root": "docs", "path": ""})])
    _goal(client, tok)
    worker.run_until_idle()
    assert _jobs()[0].status == "queued"
    r = client.put(f"{API}/{data['node_id']}/scope", json={"capabilities": ["fs.read"], "roots": [{"name": "docs"}]},
                   headers=bearer(tok))
    assert r.status_code == 200  # narrowing needs no password
    assert _jobs()[0].status == "cancelled"
    assert agent.poll_once() is None


def test_cancelling_the_task_revokes_its_lease(client, owner, worker, tmp_path, shared):
    tok = owner["access_token"]
    agent, _ = _active(client, tok, tmp_path, shared)
    scripted("research", [("local_read_file", {"root": "docs", "path": "notes/plan.txt"})])
    gid = _goal(client, tok)
    worker.run_until_idle()
    client.post(f"/api/v1/goals/{gid}/cancel", headers=bearer(tok))
    assert _jobs()[0].status == "cancelled"
    assert agent.poll_once() is None


def test_unpaired_codes_expire(client, owner, tmp_path, shared):
    tok = owner["access_token"]
    agent = _device(client, tmp_path, shared)
    code = client.post(API, json={"name": "late"}, headers=bearer(tok)).json()["pairing_code"]
    db = SessionLocal()
    node = db.scalar(select(LocalNode))
    node.enrollment_expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    db.close()
    with pytest.raises(RuntimeError, match="expired"):
        agent.pair("http://testserver", code)
