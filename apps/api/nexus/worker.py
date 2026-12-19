"""Task worker. Run standalone with `python -m nexus.worker`, or embedded in the API for development.

Durable work state lives in the database; the worker polls for runnable tasks, leases them
atomically and executes them in a bounded thread pool.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from nexus.core.config import get_settings
from nexus.core.logging import configure_logging
from nexus.db.session import SessionLocal
from nexus.models import Task
from nexus.tasks import engine
from nexus.tasks.executor import run_task

log = logging.getLogger("nexus.worker")


class Worker:
    def __init__(self, *, max_parallel: int | None = None, poll_seconds: float | None = None):
        s = get_settings()
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.max_parallel = max_parallel or s.max_parallel_tasks
        self.poll_seconds = poll_seconds if poll_seconds is not None else s.worker_poll_seconds
        self._stop = threading.Event()
        self._slots = threading.Semaphore(self.max_parallel)
        self._pool = ThreadPoolExecutor(max_workers=self.max_parallel, thread_name_prefix="nexus-task")
        self._thread: threading.Thread | None = None

    def _execute(self, task_id: uuid.UUID) -> None:
        db = SessionLocal()
        try:
            task = db.get(Task, task_id)
            if task is not None:
                run_task(db, task, worker_id=self.worker_id)
        except Exception:
            db.rollback()
            log.exception("worker_task_crashed", extra={"task_id": str(task_id)})
        finally:
            db.close()
            self._slots.release()

    def expire_approvals(self) -> None:
        from nexus.services.approvals import expire_stale
        from nexus.services.knowledge import purge_expired

        db = SessionLocal()
        try:
            expire_stale(db)
            purge_expired(db)  # memory retention
            from nexus.services.voice import purge_due_transcripts

            purge_due_transcripts(db)  # voice transcript retention
            from nexus.nodes.service import expire_jobs

            expire_jobs(db)  # unclaimed jobs and lapsed local-node leases
            db.commit()
        except Exception:
            db.rollback()
            log.exception("approval_expiry_failed")
        finally:
            db.close()

    def tick(self) -> int:
        """Claim and dispatch as many tasks as there are free slots. Returns number dispatched."""
        self.expire_approvals()
        dispatched = 0
        while self._slots.acquire(blocking=False):
            db = SessionLocal()
            try:
                task = engine.claim_next(db, self.worker_id)
            except Exception:
                db.rollback()
                log.exception("worker_claim_failed")
                task = None
            finally:
                db.close()
            if task is None:
                self._slots.release()
                break
            self._pool.submit(self._execute, task.id)
            dispatched += 1
        return dispatched

    def run_until_idle(self, max_rounds: int = 200) -> None:
        """Synchronously drain runnable work (used by tests)."""
        for _ in range(max_rounds):
            self.expire_approvals()
            db = SessionLocal()
            try:
                task = engine.claim_next(db, self.worker_id)
            finally:
                db.close()
            if task is None:
                return
            self._slots.acquire()
            self._execute(task.id)

    def loop(self) -> None:
        log.info("worker_started", extra={"worker_id": self.worker_id, "max_parallel": self.max_parallel})
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.poll_seconds)
        self._pool.shutdown(wait=True, cancel_futures=False)
        log.info("worker_stopped", extra={"worker_id": self.worker_id})

    def start_background(self) -> None:
        self._thread = threading.Thread(target=self.loop, name="nexus-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)


def main() -> None:
    configure_logging(get_settings().log_level)
    w = Worker()
    signal.signal(signal.SIGTERM, lambda *_: w.stop())
    signal.signal(signal.SIGINT, lambda *_: w.stop())
    w.loop()


if __name__ == "__main__":
    main()
