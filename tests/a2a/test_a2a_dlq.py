"""A2A DLQ behavior tests."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from brain.a2a import A2ABus
from brain.state import EventLog
from brain.db.topology import StateDatabase, resolve_db_path


def test_a2a_message_moves_to_dlq_after_max_attempts(test_env):
    db_path = test_env["state"] / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=2)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="worker",
        task="Do expensive task",
        payload={},
    )

    msg1 = bus.consume(to_agent="worker")
    assert msg1.message is not None
    bus.nack(message_id=message_id, error="transient")

    msg2 = bus.consume(to_agent="worker")
    assert msg2.message is not None
    bus.nack(message_id=message_id, error="still failing")

    dlq = bus.dlq_items()
    assert dlq
    assert dlq[0]["message_id"] == message_id
    assert "failing" in (dlq[0]["error"] or "")

    with sqlite3.connect(runtime_db_path) as conn:
        row = conn.execute(
            "SELECT status FROM a2a_messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "dlq"

    # DLQ'd messages should be terminal and no longer consumed.
    next_msg = bus.consume(to_agent="worker")
    assert next_msg.message is None
    assert next_msg.reason == "empty"


def test_a2a_dlq_replay_requeues_message_and_can_delete_row(test_env):
    db_path = test_env["state"] / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=2)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="worker",
        task="Do expensive task",
        payload={"kind": "analysis"},
    )
    assert bus.consume(to_agent="worker").message is not None
    assert bus.nack(message_id=message_id, error="transient") is True
    assert bus.consume(to_agent="worker").message is not None
    assert bus.nack(message_id=message_id, error="still failing") is True

    dlq = bus.dlq_items()
    assert dlq
    dlq_id = int(dlq[0]["id"])

    replayed = bus.replay_dlq(dlq_id=dlq_id, to_agent="worker_replay", delete_after_replay=True)
    assert len(replayed) == 1
    assert replayed[0]["source_message_id"] == message_id
    assert replayed[0]["to_agent"] == "worker_replay"
    assert replayed[0]["replayed_message_id"].startswith("a2a_")

    replayed_msg = bus.consume(to_agent="worker_replay")
    assert replayed_msg.message is not None
    assert replayed_msg.message.payload.get("kind") == "analysis"

    with sqlite3.connect(runtime_db_path) as conn:
        row = conn.execute("SELECT COUNT(*) FROM a2a_dlq WHERE id = ?", (dlq_id,)).fetchone()
    assert row is not None
    assert int(row[0]) == 0


def test_a2a_dlq_replay_dry_run_does_not_enqueue_or_delete(test_env):
    db_path = test_env["state"] / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=2)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="worker",
        task="Preview replay only",
        payload={"kind": "preview"},
    )
    assert bus.consume(to_agent="worker").message is not None
    assert bus.nack(message_id=message_id, error="e1") is True
    assert bus.consume(to_agent="worker").message is not None
    assert bus.nack(message_id=message_id, error="e2") is True

    dlq = bus.dlq_items()
    assert dlq
    dlq_id = int(dlq[0]["id"])

    replayed = bus.replay_dlq(dlq_id=dlq_id, dry_run=True, delete_after_replay=True)
    assert len(replayed) == 1
    assert replayed[0]["source_message_id"] == message_id
    assert replayed[0]["dry_run"] is True
    assert replayed[0]["replayed_message_id"] is None

    # No replay message should exist.
    replay_msg = bus.consume(to_agent="worker")
    assert replay_msg.message is None

    # DLQ row should remain untouched in dry-run mode.
    with sqlite3.connect(runtime_db_path) as conn:
        row = conn.execute("SELECT COUNT(*) FROM a2a_dlq WHERE id = ?", (dlq_id,)).fetchone()
    assert row is not None
    assert int(row[0]) == 1


def test_a2a_dlq_replay_can_filter_by_from_agent_and_task(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=2)

    def _to_dlq(from_agent: str, task: str) -> str:
        mid = bus.publish(from_agent=from_agent, to_agent="worker", task=task, payload={})
        assert bus.consume(to_agent="worker").message is not None
        assert bus.nack(message_id=mid, error="e1") is True
        assert bus.consume(to_agent="worker").message is not None
        assert bus.nack(message_id=mid, error="e2") is True
        return mid

    keep_mid = _to_dlq("planner_a", "Task A")
    _ = _to_dlq("planner_b", "Task B")

    replayed = bus.replay_dlq(from_agent="planner_a", task="Task A", limit=10, dry_run=True)
    assert len(replayed) == 1
    assert replayed[0]["source_message_id"] == keep_mid


def test_a2a_dlq_replay_can_filter_by_moved_at_window(test_env):
    db_path = test_env["state"] / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=2)

    def _to_dlq(task: str) -> str:
        mid = bus.publish(from_agent="planner", to_agent="worker", task=task, payload={})
        assert bus.consume(to_agent="worker").message is not None
        assert bus.nack(message_id=mid, error="e1") is True
        assert bus.consume(to_agent="worker").message is not None
        assert bus.nack(message_id=mid, error="e2") is True
        return mid

    old_mid = _to_dlq("Old Task")
    new_mid = _to_dlq("New Task")

    old_ts = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with sqlite3.connect(runtime_db_path) as conn:
        conn.execute(
            "UPDATE a2a_dlq SET moved_at = ? WHERE message_id = ?",
            (old_ts, old_mid),
        )
        conn.commit()

    cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    replayed_recent = bus.replay_dlq(moved_since=cutoff, limit=10, dry_run=True)
    assert len(replayed_recent) == 1
    assert replayed_recent[0]["source_message_id"] == new_mid

    replayed_old = bus.replay_dlq(moved_before=cutoff, limit=10, dry_run=True)
    assert len(replayed_old) == 1
    assert replayed_old[0]["source_message_id"] == old_mid
