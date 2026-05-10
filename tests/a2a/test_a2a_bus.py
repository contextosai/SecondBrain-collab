"""A2A bus publish/continue/consume/ack tests."""

from __future__ import annotations

import sqlite3
import time
from base64 import urlsafe_b64encode

import pytest

from brain.a2a import A2ABus, A2AListTasksRequest, A2APart, A2AProtocolMessage
from brain.state import EventLog
from brain.db.topology import StateDatabase, db_path_for


def test_a2a_bus_roundtrip_ack(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Summarize policy changes",
        payload={"topic": "policy"},
        correlation_id="trace_1",
    )

    consumed = bus.consume(to_agent="researcher")
    assert consumed.message is not None
    assert consumed.message.message_id == message_id
    assert consumed.message.attempt == 1

    acked = bus.ack(message_id=message_id, result={"status": "done"})
    assert acked is True

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, db_path)) as conn:
        row = conn.execute(
            "SELECT status FROM a2a_messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "acked"


def test_a2a_bus_rejects_duplicate_explicit_message_id(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    first_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Summarize policy changes",
        message_id="a2a_idem_duplicate_guard",
    )

    assert first_id == "a2a_idem_duplicate_guard"
    with pytest.raises(ValueError, match="A2A message already exists"):
        bus.publish(
            from_agent="planner",
            to_agent="researcher",
            task="Summarize policy changes",
            message_id="a2a_idem_duplicate_guard",
        )

    consumed = bus.consume(to_agent="researcher")
    assert consumed.reason == "ok"
    assert consumed.message is not None
    assert consumed.message.message_id == first_id
    assert bus.consume(to_agent="researcher").reason == "empty"


def test_a2a_bus_does_not_rewrite_terminal_messages(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Complete directly",
    )

    assert bus.ack(message_id=message_id, result={"status": "done"}) is True
    assert bus.nack(message_id=message_id, error="late failure") is False
    assert bus.ack(message_id=message_id, result={"status": "overwritten"}) is False

    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, db_path)) as conn:
        row = conn.execute(
            "SELECT status, result_json FROM a2a_messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "acked"
    assert "done" in row[1]
    assert "overwritten" not in row[1]
    assert bus.dlq_items() == []


def test_a2a_bus_nack_pending_message_counts_attempts(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=2)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Retry without explicit consume",
    )

    assert bus.nack(message_id=message_id, error="first failure") is True
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, db_path)) as conn:
        row = conn.execute(
            "SELECT status, attempt FROM a2a_messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
    assert row == ("pending", 1)

    consumed = bus.consume(to_agent="researcher")
    assert consumed.message is not None
    assert consumed.message.attempt == 2
    assert bus.nack(message_id=message_id, error="second failure") is True
    assert bus.dlq_items()[0]["attempt"] == 2


def test_a2a_bus_claims_exact_message_by_id(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    first_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="First task",
        payload={"ordinal": 1},
    )
    second_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Second task",
        payload={"ordinal": 2},
    )

    claimed = bus.claim_message(second_id)
    assert claimed.reason == "ok"
    assert claimed.message is not None
    assert claimed.message.message_id == second_id
    assert claimed.message.task == "Second task"
    assert claimed.message.attempt == 1

    consumed = bus.consume(to_agent="researcher")
    assert consumed.reason == "ok"
    assert consumed.message is not None
    assert consumed.message.message_id == first_id


def test_a2a_bus_can_continue_existing_task_with_protocol_history(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    first_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Draft summary",
        payload={
            "a2a_message": A2AProtocolMessage(
                messageId="msg_client_1",
                contextId="ctx_a2a_1",
                role="ROLE_USER",
                parts=[A2APart(text="Draft summary", mediaType="text/plain")],
            ).model_dump(by_alias=True, exclude_none=True)
        },
        correlation_id="ctx_a2a_1",
    )

    continued = bus.continue_task(
        task_id=f"task_{first_id}",
        task="Refine summary",
        payload={
            "a2a_message": A2AProtocolMessage(
                messageId="msg_client_2",
                taskId=f"task_{first_id}",
                role="ROLE_USER",
                parts=[
                    A2APart(text="Refine summary", mediaType="text/plain"),
                    A2APart(data={"tone": "concise"}, mediaType="application/json"),
                ],
            ).model_dump(by_alias=True, exclude_none=True)
        },
    )

    assert continued.id == f"task_{first_id}"
    assert continued.context_id == "ctx_a2a_1"
    assert continued.history is not None
    assert [message.message_id for message in continued.history] == ["msg_client_1", "msg_client_2"]
    assert continued.history[1].parts[1].data == {"tone": "concise"}

    consumed = bus.claim_message(first_id)
    assert consumed.reason == "ok"
    assert consumed.message is not None
    assert consumed.message.request_message().message_id == "msg_client_2"
    projected = bus.get_task(f"task_{first_id}", history_length=10)
    assert projected.history is not None
    assert len(projected.history) == 2


def test_a2a_bus_persists_replayable_task_event_sequences(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    message_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Summarize policy changes",
        payload={"topic": "policy"},
        correlation_id="trace_events_1",
    )
    consumed = bus.consume(to_agent="researcher")
    assert consumed.message is not None
    assert bus.ack(message_id=message_id, result={"status": "done"}) is True

    task_id = f"task_{message_id}"
    events = bus.list_task_events(task_id)
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    assert events[0].payload["task"]["id"] == task_id
    assert any(
        event.payload.get("statusUpdate", {}).get("status", {}).get("state")
        == "TASK_STATE_COMPLETED"
        for event in events
    )

    replayed = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3).list_task_events(
        task_id,
        after_sequence=2,
    )
    assert replayed
    assert all(event.sequence > 2 for event in replayed)


def test_a2a_bus_serializes_raw_protocol_parts_in_task_events(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    raw_payload = b"\xff\x00"
    message_id = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Handle binary part",
        payload={
            "a2a_message": A2AProtocolMessage(
                messageId="msg_raw_1",
                role="ROLE_USER",
                parts=[A2APart(raw=raw_payload, mediaType="application/octet-stream")],
            ).model_dump(by_alias=True, exclude_none=True)
        },
    )

    events = bus.list_task_events(f"task_{message_id}")
    raw_part = events[0].payload["task"]["history"][0]["parts"][0]["raw"]
    assert raw_part == urlsafe_b64encode(raw_payload).decode("ascii")


def test_a2a_bus_list_tasks_only_returns_next_token_when_more_rows_exist(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    for index in range(2):
        bus.publish(from_agent="planner", to_agent="researcher", task=f"Task {index}")

    exact_page = bus.list_tasks(A2AListTasksRequest(pageSize=2))
    assert len(exact_page.tasks) == 2
    assert exact_page.next_page_token == ""

    bus.publish(from_agent="planner", to_agent="researcher", task="Task 2")
    first_page = bus.list_tasks(A2AListTasksRequest(pageSize=2))
    assert len(first_page.tasks) == 2
    assert first_page.next_page_token

    second_page = bus.list_tasks(
        A2AListTasksRequest(pageSize=2, pageToken=first_page.next_page_token)
    )
    assert len(second_page.tasks) == 1
    assert second_page.next_page_token == ""


def test_a2a_bus_consume_batch_claims_multiple_messages(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    ids = [
        bus.publish(
            from_agent="planner",
            to_agent="researcher",
            task=f"Task {i}",
            payload={"ordinal": i},
        )
        for i in range(5)
    ]

    batch = bus.consume_batch(to_agent="researcher", batch_size=3)
    assert batch.reason == "ok"
    assert [m.message_id for m in batch.messages] == ids[:3]
    assert all(m.status == "in_progress" for m in batch.messages)
    assert all(m.attempt == 1 for m in batch.messages)

    remaining = bus.consume_batch(to_agent="researcher", batch_size=10)
    assert remaining.reason == "ok"
    assert [m.message_id for m in remaining.messages] == ids[3:]


def test_a2a_bus_consume_batch_empty_queue_reports_empty(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    batch = bus.consume_batch(to_agent="nobody", batch_size=5)
    assert batch.reason == "empty"
    assert batch.messages == []


def test_a2a_bus_consume_batch_rejects_invalid_size(test_env):
    db_path = test_env["state"] / "events.db"
    bus = A2ABus(db_path=db_path, max_attempts=3)

    with pytest.raises(ValueError):
        bus.consume_batch(to_agent="researcher", batch_size=0)


def test_a2a_bus_consume_long_poll_returns_available_message_immediately(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    mid = bus.publish(
        from_agent="planner",
        to_agent="researcher",
        task="Ready now",
    )

    start = time.monotonic()
    result = bus.consume_long_poll(to_agent="researcher", max_wait_ms=2_000, poll_interval_ms=20)
    elapsed = time.monotonic() - start

    assert result.reason == "ok"
    assert result.message is not None
    assert result.message.message_id == mid
    assert elapsed < 0.5


def test_a2a_bus_consume_long_poll_times_out_when_empty(test_env):
    db_path = test_env["state"] / "events.db"
    event_log = EventLog(db_path)
    bus = A2ABus(db_path=db_path, event_log=event_log, max_attempts=3)

    start = time.monotonic()
    result = bus.consume_long_poll(to_agent="nobody", max_wait_ms=150, poll_interval_ms=25)
    elapsed = time.monotonic() - start

    assert result.message is None
    assert result.reason == "empty"
    assert elapsed >= 0.1
