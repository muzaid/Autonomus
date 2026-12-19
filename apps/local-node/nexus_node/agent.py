"""The NEXUS local node agent.

Connects outbound only (HTTPS polling): there is no listening port. Every request is signed with the
device key; every job is verified against the server key pinned at pairing before anything runs.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import secrets
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from nexus_node import __version__, crypto, sandbox
from nexus_node.code_runner import docker_available, run_python

log = logging.getLogger("nexus_node")

API = "/api/v1/local-nodes"
ALL_CAPABILITIES = ("fs.list", "fs.read", "fs.write", "code.run")
TOOL_CAPABILITY = {"local_list_files": "fs.list", "local_read_file": "fs.read", "local_write_file": "fs.write",
                   "local_run_code": "code.run"}


class JobRejected(Exception):
    """The device refuses to run this job."""


class DeviceBlocked(Exception):
    """The server revoked or quarantined this device."""


class ServerRefused(Exception):
    """The server answered with an error (e.g. the job was cancelled or the lease expired)."""

    def __init__(self, status_code: int, body: dict):
        self.status_code, self.body = status_code, body
        err = body.get("error") or {}
        self.code = err.get("code", "")
        super().__init__(f"{status_code} {self.code}: {err.get('message', '')}")


def default_home() -> str:
    if os.environ.get("NEXUS_NODE_HOME"):
        return os.environ["NEXUS_NODE_HOME"]
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "nexus-node")


def _now() -> datetime:
    return datetime.now(UTC)


class NodeAgent:
    def __init__(self, home: str | None = None, *, http: httpx.Client | None = None, check_docker: bool = True):
        self.home = home or default_home()
        os.makedirs(self.home, exist_ok=True)
        self.config_path = os.path.join(self.home, "config.json")
        self.key_path = os.path.join(self.home, "device_key.pem")
        self.nonces_path = os.path.join(self.home, "seen_jobs.json")
        self.config: dict[str, Any] = self._load(self.config_path, {})
        self._http = http
        self._docker = docker_available() if check_docker else False
        self.granted: dict[str, Any] = {"capabilities": [], "roots": []}
        self.status: str | None = None

    # ------------------------------------------------------------ local state

    @staticmethod
    def _load(path: str, default):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default

    def _save(self, path: str, data) -> None:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)

    def save_config(self) -> None:
        self._save(self.config_path, self.config)

    @property
    def paired(self) -> bool:
        return bool(self.config.get("node_id") and os.path.exists(self.key_path))

    def roots(self) -> list[sandbox.Root]:
        return [sandbox.Root(r["name"], r["path"], bool(r.get("writable"))) for r in self.config.get("roots", [])]

    def offered_capabilities(self) -> list[str]:
        enabled = self.config.get("capabilities", list(ALL_CAPABILITIES))
        return [c for c in enabled if c in ALL_CAPABILITIES and (c != "code.run" or self._docker)]

    def _roots_report(self) -> list[dict[str, Any]]:
        return [{"name": r.name, "path": r.real, "writable": r.writable} for r in self.roots()]

    # ------------------------------------------------------------ transport

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(base_url=self.config["server_url"], timeout=30.0)
        return self._http

    def _path(self, endpoint: str) -> str:
        prefix = urlparse(self.config.get("server_url", "")).path.rstrip("/")
        return f"{prefix}{API}{endpoint}"

    def _signed(self, endpoint: str, body: dict[str, Any] | None = None) -> httpx.Response:
        key = crypto.load_key(self.key_path)
        path = self._path(endpoint)
        raw = json.dumps(body or {}, separators=(",", ":")).encode("utf-8")
        ts, nonce = _now().isoformat(), secrets.token_urlsafe(24)
        sig = crypto.sign(key, crypto.request_message("POST", path, ts, nonce, raw))
        r = self.http.post(path, content=raw, headers={
            "Content-Type": "application/json", "X-Nexus-Node": self.config["node_id"], "X-Nexus-Timestamp": ts,
            "X-Nexus-Nonce": nonce, "X-Nexus-Signature": sig})
        if r.status_code == 403:
            code = (r.json().get("error") or {}).get("code", "")
            if code in ("node_revoked", "node_quarantined"):
                self.status = code.removeprefix("node_")
                raise DeviceBlocked(r.json()["error"]["message"])
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = {}
            raise ServerRefused(r.status_code, body)
        return r

    def _absorb(self, data: dict[str, Any]) -> None:
        self.status = data.get("status")
        self.granted = data.get("granted") or self.granted

    # ------------------------------------------------------------ pairing

    def pair(self, server_url: str, code: str) -> dict[str, Any]:
        if self.paired:
            raise RuntimeError(f"This device is already paired (config in {self.home}). Remove it to pair again.")
        self.config["server_url"] = server_url.rstrip("/")
        key = crypto.load_key(self.key_path) if os.path.exists(self.key_path) else crypto.generate_key(self.key_path)
        pk = crypto.public_key_b64(key)
        norm = "".join(ch for ch in code.upper() if ch.isalnum())
        proof = crypto.sign(key, crypto.canonical_json(
            {"purpose": "nexus-node-register", "code": norm, "public_key": pk}).encode("utf-8"))
        r = self.http.post(self._path("/register"), json={
            "code": code, "public_key": pk, "proof": proof, "platform": f"{platform.system()} {platform.release()}",
            "agent_version": __version__, "capabilities": self.offered_capabilities(), "roots": self._roots_report()})
        if r.status_code >= 400:
            raise RuntimeError(f"Pairing failed: {r.json().get('error', {}).get('message', r.text)}")
        data = r.json()
        if data["fingerprint"] != crypto.fingerprint(pk):
            raise RuntimeError("The server reported a different device fingerprint; pairing aborted")
        self.config.update(node_id=data["node_id"], name=data["name"], server_public_key=data["server_public_key"])
        self.save_config()
        self.status = data["status"]
        return data

    # ------------------------------------------------------------ protocol

    def heartbeat(self) -> dict[str, Any]:
        data = self._signed("/heartbeat", {"agent_version": __version__, "capabilities": self.offered_capabilities(),
                                           "roots": self._roots_report()}).json()
        self._absorb(data)
        return data

    def poll_once(self) -> str | None:
        """Claim at most one job, verify and run it, submit the signed result. Returns the job status."""
        data = self._signed("/jobs/claim").json()
        self._absorb(data)
        job = data.get("job")
        if not job:
            return None
        try:
            self.verify_job(job, data.get("signature", ""))
            status, result, error = self.execute(job)
        except JobRejected as exc:
            status, result, error = "failed", None, f"Rejected by the device: {exc}"
        except sandbox.SandboxViolation as exc:
            status, result, error = "failed", None, f"Blocked by the device sandbox: {exc}"
        except Exception as exc:  # never leak local details beyond the exception type
            log.exception("job_crashed")
            status, result, error = "failed", None, f"The device failed to run the job ({type(exc).__name__})"
        log.info("job_finished", extra={"job_id": job.get("job_id"), "capability": job.get("capability"),
                                        "status": status})
        self.submit(job, status, result, error)
        return status

    def submit(self, job: dict[str, Any], status: str, result: dict | None, error: str | None) -> dict[str, Any]:
        receipt = {"job_id": job["job_id"], "nonce": job["nonce"], "payload_hash": crypto.payload_hash(job),
                   "status": status, "result_hash": crypto.payload_hash(result if status == "succeeded" else {"error": error}),
                   "finished_at": _now().isoformat()}
        key = crypto.load_key(self.key_path)
        body = {"status": status, "result": result, "error": error, "receipt": receipt,
                "receipt_signature": crypto.sign(key, crypto.canonical_json(receipt).encode("utf-8"))}
        try:
            return self._signed(f"/jobs/{job['job_id']}/result", body).json()
        except ServerRefused as exc:  # e.g. the job was cancelled meanwhile: the result is discarded
            log.warning("result_refused job=%s: %s", job["job_id"], exc)
            return {"refused": True, "code": exc.code}

    # ------------------------------------------------------------ verification

    def _remember_nonce(self, nonce: str, expires_at: datetime) -> None:
        seen = {n: e for n, e in self._load(self.nonces_path, {}).items() if datetime.fromisoformat(e) > _now()}
        if nonce in seen:
            raise JobRejected("This job was already received once (replay)")
        seen[nonce] = expires_at.isoformat()
        self._save(self.nonces_path, seen)

    def verify_job(self, job: dict[str, Any], signature: str) -> None:
        pinned = self.config.get("server_public_key")
        if not pinned or not crypto.verify(pinned, crypto.canonical_json(job).encode("utf-8"), signature):
            raise JobRejected("The job signature does not match the server key pinned at pairing")
        if job.get("v") != 1 or job.get("node_id") != self.config.get("node_id"):
            raise JobRejected("The job is addressed to a different device")
        try:
            expires = datetime.fromisoformat(job["expires_at"])
        except (KeyError, ValueError):
            raise JobRejected("The job has no valid expiry") from None
        if expires <= _now():
            raise JobRejected("The job expired before it reached the device")
        cap = job.get("capability")
        if TOOL_CAPABILITY.get(job.get("tool", "")) != cap or cap not in (job.get("grant") or {}).get("capabilities", []):
            raise JobRejected("The job's tool and capability do not match its grant")
        if cap not in self.offered_capabilities():
            raise JobRejected(f"This device does not allow {cap}")
        if cap.startswith("fs."):
            self._root_for(job)  # raises if the folder is not allowed here
        self._remember_nonce(job["nonce"], expires)

    def _root_for(self, job: dict[str, Any]) -> sandbox.Root:
        name = (job.get("args") or {}).get("root")
        local = next((r for r in self.roots() if r.name == name), None)
        granted = next((r for r in (job.get("grant") or {}).get("roots", []) if r.get("name") == name), None)
        if local is None or granted is None:
            raise JobRejected(f"The folder '{name}' is not shared by this device")
        if os.path.normcase(os.path.realpath(granted["path"])) != os.path.normcase(local.real):
            raise JobRejected(f"The folder '{name}' points somewhere else on this device than the server granted")
        if job["capability"] == "fs.write" and not (local.writable and granted.get("writable")):
            raise JobRejected(f"The folder '{name}' is read-only")
        return local

    # ------------------------------------------------------------ execution

    def execute(self, job: dict[str, Any]) -> tuple[str, dict | None, str | None]:
        cap, args = job["capability"], job.get("args") or {}
        if cap == "fs.list":
            return "succeeded", sandbox.list_dir(self._root_for(job), args.get("path", "")), None
        if cap == "fs.read":
            limit = min(int(args.get("max_bytes", 100_000)), int(job["limits"]["max_output_bytes"]))
            return "succeeded", sandbox.read_text(self._root_for(job), args.get("path", ""), limit), None
        if cap == "fs.write":
            return "succeeded", sandbox.create_file(self._root_for(job), args["path"], args["content"]), None
        if cap == "code.run":
            timeout = min(int(args.get("timeout_seconds", 20)), int(job["limits"]["timeout_seconds"]))
            return "succeeded", run_python(args["code"], timeout), None
        raise JobRejected(f"Unknown capability {cap}")

    def run_forever(self, interval: float = 2.0, heartbeat_every: float = 30.0) -> None:
        last_beat = 0.0
        while True:
            try:
                if time.monotonic() - last_beat >= heartbeat_every:
                    self.heartbeat()
                    last_beat = time.monotonic()
                    log.info("heartbeat", extra={"status": self.status})
                if self.status == "active" and self.poll_once():
                    continue  # there may be more work queued
            except DeviceBlocked as exc:
                log.error("device_blocked: %s", exc)
                return
            except ServerRefused as exc:
                log.warning("server_refused: %s", exc)
            except httpx.HTTPError as exc:
                log.warning("server_unreachable: %s", type(exc).__name__)
            time.sleep(interval)
