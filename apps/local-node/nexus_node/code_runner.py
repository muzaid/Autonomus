"""`code.run`: run a Python snippet in a disposable Docker container.

The container has no network, a read-only root filesystem, a small tmpfs, no Linux capabilities,
no privilege escalation, an unprivileged user, and CPU / memory / process / time limits. No host
folder is mounted. If Docker is not available the capability is simply not offered: there is no
unsandboxed fallback.
"""

from __future__ import annotations

import shutil
import subprocess
import uuid

DEFAULT_IMAGE = "python:3.12-alpine"
MAX_STREAM = 100_000


def docker_available() -> bool:
    exe = shutil.which("docker")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "info", "--format", "{{.ServerVersion}}"], capture_output=True,
                              timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def docker_command(name: str, image: str, *, memory_mb: int = 256, cpus: float = 1.0) -> list[str]:
    return [
        "docker", "run", "--rm", "-i", "--name", name,
        "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,size=16m,noexec",
        "--memory", f"{memory_mb}m", "--memory-swap", f"{memory_mb}m",
        "--cpus", str(cpus), "--pids-limit", "64",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534", "--workdir", "/tmp",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        image, "python", "-I", "-",
    ]


def run_python(code: str, timeout_seconds: int, *, image: str = DEFAULT_IMAGE) -> dict:
    name = f"nexus-job-{uuid.uuid4().hex[:12]}"
    cmd = docker_command(name, image)
    try:
        proc = subprocess.run(cmd, input=code.encode("utf-8"), capture_output=True, timeout=timeout_seconds)
        return {"exit_code": proc.returncode, "stdout": proc.stdout.decode("utf-8", "replace")[:MAX_STREAM],
                "stderr": proc.stderr.decode("utf-8", "replace")[:MAX_STREAM], "timed_out": False,
                "sandbox": f"docker:{image}"}
    except subprocess.TimeoutExpired as exc:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20)
        return {"exit_code": None, "stdout": (exc.stdout or b"").decode("utf-8", "replace")[:MAX_STREAM],
                "stderr": f"Stopped after {timeout_seconds}s", "timed_out": True, "sandbox": f"docker:{image}"}
