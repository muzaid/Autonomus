"""State machine, leases, retries, cancellation and idempotency against a real (migrated) database."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from nexus.db.base import utcnow
from nexus.db.session import SessionLocal
from nexus.models import Goal, ImmutableRecordError, Task, TaskDependency, TaskEvent, User
from nexus.tasks import engine


@pytest.fixture()
def ctx(client, owner):
    db = SessionLocal()
    user = db.scalar(select(User))
    goal = Goal(workspace_id=user.workspace_id, owner_id=user.id, title="g", objective="o", status="running",
                success_criteria=[], constraints=[], clarifications=[])
    db.add(goal)
    db.commit()
    yield db, user, goal
    db.close()


def _task(db, user, goal, **kw):
    t = engine.create_task(db, workspace_id=user.workspace_id, goal_id=goal.id, title=kw.pop("title", "t"),
                           kind="execute", agent_name="research", agent_id=None, **kw)
    db.commit()
    return t


def _events(db, t):
    return list(db.scalars(select(TaskEvent).where(TaskEvent.task_id == t.id).order_by(TaskEvent.created_at)))


def test_invalid_transition_rejected_and_events_appended(ctx):
    db, user, goal = ctx
    t = _task(db, user, goal)
    with pytest.raises(engine.InvalidTransition):
        engine.transition(db, t, "verified", actor_type="system")
    engine.transition(db, t, "cancelled", actor_type="user", actor_id="u")
    db.commit()
    with pytest.raises(engine.InvalidTransition):
        engine.transition(db, t, "queued", actor_type="system")  # cancelled is terminal
    evs = _events(db, t)
    assert [e.event_type for e in evs] == ["created", "status_changed"]
    assert (evs[1].from_status, evs[1].to_status) == ("queued", "cancelled")


def test_task_events_are_immutable(ctx):
    db, user, goal = ctx
    t = _task(db, user, goal)
    ev = _events(db, t)[0]
    ev.payload = {"tampered": True}
    with pytest.raises(ImmutableRecordError):
        db.flush()
    db.rollback()


def test_lease_is_exclusive(ctx):
    db, user, goal = ctx
    _task(db, user, goal)
    first = engine.claim_next(db, "worker-a")
    assert first is not None and first.lease_owner == "worker-a" and first.attempts == 1
    other = SessionLocal()
    assert engine.claim_next(other, "worker-b") is None
    other.close()


def test_expired_lease_is_recovered(ctx):
    db, user, goal = ctx
    t = _task(db, user, goal)
    engine.claim_next(db, "dead-worker")
    db.refresh(t)
    t.lease_expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    again = engine.claim_next(db, "worker-b")
    assert again is not None and again.id == t.id and again.lease_owner == "worker-b" and again.attempts == 2
    assert _events(db, t)[-1].payload["recovered_expired_lease"] is True
    # The crashed worker can no longer write results.
    assert engine.complete(db, t, {"x": 1}, worker_id="dead-worker") is False
    db.refresh(t)
    assert t.status == "running" and t.output is None


def test_retry_with_backoff_then_exhaustion(ctx):
    db, user, goal = ctx
    t = _task(db, user, goal, max_attempts=2)
    engine.claim_next(db, "w")
    assert engine.fail(db, t, "boom", retryable=True, worker_id="w")
    db.commit()
    assert t.status == "retrying" and t.next_run_at is not None
    engine.claim_next(db, "w")
    engine.fail(db, t, "boom again", retryable=True, worker_id="w")
    db.commit()
    assert t.status == "failed" and t.attempts == 2


def test_non_retryable_failure_fails_immediately(ctx):
    db, user, goal = ctx
    t = _task(db, user, goal)
    engine.claim_next(db, "w")
    engine.fail(db, t, "config missing", retryable=False, worker_id="w")
    db.commit()
    assert t.status == "failed" and t.attempts == 1


def test_dependencies_gate_claiming(ctx):
    db, user, goal = ctx
    a = _task(db, user, goal, title="a")
    b = _task(db, user, goal, title="b")
    db.add(TaskDependency(task_id=b.id, depends_on_task_id=a.id))
    db.commit()
    got = engine.claim_next(db, "w")
    assert got.id == a.id
    assert engine.claim_next(db, "w") is None  # b waits for a
    engine.complete(db, a, {"ok": True}, worker_id="w")
    db.commit()
    assert engine.claim_next(db, "w").id == b.id


def test_cancel_cascades_to_dependents_and_discards_running_result(ctx):
    db, user, goal = ctx
    a = _task(db, user, goal, title="a")
    b = _task(db, user, goal, title="b")
    db.add(TaskDependency(task_id=b.id, depends_on_task_id=a.id))
    db.commit()
    engine.claim_next(db, "w")
    n = engine.cancel(db, a, actor_type="user", actor_id="u")
    db.commit()
    assert n == 2
    db.refresh(b)
    assert a.status == "cancelled" and b.status == "cancelled"
    assert engine.complete(db, a, {"late": True}, worker_id="w") is False
    db.refresh(a)
    assert a.output is None


def test_paused_goal_tasks_are_not_claimed(ctx):
    db, user, goal = ctx
    _task(db, user, goal)
    goal.status = "paused"
    db.commit()
    assert engine.claim_next(db, "w") is None
    goal.status = "running"
    db.commit()
    assert engine.claim_next(db, "w") is not None


def test_idempotency_key_returns_existing_task(ctx):
    db, user, goal = ctx
    a = _task(db, user, goal, idempotency_key="k1")
    b = _task(db, user, goal, idempotency_key="k1")
    assert a.id == b.id
    assert len(list(db.scalars(select(Task)))) == 1


def test_manual_retry_resets_attempts(ctx):
    db, user, goal = ctx
    t = _task(db, user, goal, max_attempts=1)
    engine.claim_next(db, "w")
    engine.fail(db, t, "x", retryable=True, worker_id="w")
    db.commit()
    assert t.status == "failed"
    engine.retry(db, t, user_id=user.id)
    db.commit()
    assert t.status == "queued" and t.attempts == 0 and t.error is None
