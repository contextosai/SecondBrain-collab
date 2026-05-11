"""CLI smoke tests for A2A queue and agent-card operations."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _parse_payload(stdout: str) -> dict:
    payload = json.loads(stdout.strip())
    assert isinstance(payload, dict)
    return payload


def test_a2a_cli_roundtrip_publish_consume_ack(test_env) -> None:
    _ = test_env

    published = runner.invoke(
        app,
        [
            "a2a",
            "publish",
            "planner",
            "worker",
            "Draft migration summary",
            "--payload-json",
            '{"topic":"migration"}',
            "--json",
        ],
    )
    assert published.exit_code == 0
    publish_payload = _parse_payload(published.stdout)
    message_id = str(publish_payload["message_id"])
    assert message_id.startswith("a2a_")

    consumed = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
    assert consumed.exit_code == 0
    consumed_payload = _parse_payload(consumed.stdout)
    assert consumed_payload["reason"] == "ok"
    message = consumed_payload["message"]
    assert isinstance(message, dict)
    assert message["message_id"] == message_id
    assert message["attempt"] == 1
    task = consumed_payload["task"]
    assert isinstance(task, dict)
    assert task["status"]["state"] == "TASK_STATE_WORKING"

    acked = runner.invoke(
        app,
        ["a2a", "ack", message_id, "--result-json", '{"status":"done"}', "--json"],
    )
    assert acked.exit_code == 0
    ack_payload = _parse_payload(acked.stdout)
    assert ack_payload["ok"] is True

    status = runner.invoke(app, ["a2a", "status", "--json"])
    assert status.exit_code == 0
    status_payload = _parse_payload(status.stdout)
    statuses = status_payload.get("statuses", {})
    assert isinstance(statuses, dict)
    assert int(statuses.get("acked", 0)) >= 1


def test_a2a_cli_execute_runs_local_worker(test_env, monkeypatch) -> None:
    _ = test_env

    class _FakeRuntime:
        def execute_message(self, message_id: str):  # type: ignore[no-untyped-def]
            from brain.agent_builder.runtime import ExecutionResult

            return ExecutionResult(
                message_id=message_id,
                task_id=f"task_{message_id}",
                context_id="ctx_exec_1",
                to_agent_id="worker",
                intent="Draft migration summary",
                status="completed",
                result={"text": "done"},
            )

    monkeypatch.setattr(
        "brain.agent_builder.runtime.AgentRuntime.from_settings",
        classmethod(lambda cls, settings, **kwargs: _FakeRuntime()),
    )

    published = runner.invoke(
        app,
        [
            "a2a",
            "publish",
            "planner",
            "worker",
            "Draft migration summary",
            "--json",
        ],
    )
    assert published.exit_code == 0
    message_id = str(_parse_payload(published.stdout)["message_id"])

    executed = runner.invoke(app, ["a2a", "execute", message_id, "--json"])
    assert executed.exit_code == 0
    payload = _parse_payload(executed.stdout)
    assert payload["execution"]["message_id"] == message_id
    assert payload["execution"]["status"] == "completed"
    assert payload["execution"]["result"]["text"] == "done"


def test_a2a_cli_dlq_flow_is_terminal(test_env) -> None:
    _ = test_env

    published = runner.invoke(
        app,
        [
            "a2a",
            "publish",
            "planner",
            "worker",
            "Perform expensive analysis",
            "--json",
        ],
    )
    assert published.exit_code == 0
    message_id = str(_parse_payload(published.stdout)["message_id"])

    consume1 = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
    assert consume1.exit_code == 0
    assert _parse_payload(consume1.stdout)["reason"] == "ok"
    nack1 = runner.invoke(app, ["a2a", "nack", message_id, "--error", "transient", "--json"])
    assert nack1.exit_code == 0
    assert _parse_payload(nack1.stdout)["ok"] is True

    consume2 = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
    assert consume2.exit_code == 0
    assert _parse_payload(consume2.stdout)["reason"] == "ok"
    nack2 = runner.invoke(app, ["a2a", "nack", message_id, "--error", "still failing", "--json"])
    assert nack2.exit_code == 0
    assert _parse_payload(nack2.stdout)["ok"] is True

    consume3 = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
    assert consume3.exit_code == 0
    assert _parse_payload(consume3.stdout)["reason"] == "ok"
    nack3 = runner.invoke(app, ["a2a", "nack", message_id, "--error", "terminal", "--json"])
    assert nack3.exit_code == 0
    assert _parse_payload(nack3.stdout)["ok"] is True

    consume4 = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
    assert consume4.exit_code == 0
    assert _parse_payload(consume4.stdout)["reason"] == "empty"

    dlq = runner.invoke(app, ["a2a", "dlq", "--json"])
    assert dlq.exit_code == 0
    dlq_payload = _parse_payload(dlq.stdout)
    items = dlq_payload.get("items", [])
    assert isinstance(items, list)
    assert any(
        str(item.get("message_id")) == message_id for item in items if isinstance(item, dict)
    )


def test_a2a_cli_card_upsert_and_list(test_env) -> None:
    _ = test_env

    upserted = runner.invoke(
        app,
        [
            "a2a",
            "card-upsert",
            "agent.research.v1",
            "Research Agent",
            "--capabilities-json",
            '["summarize","retrieve"]',
            "--endpoint",
            "internal://a2a/research",
            "--json",
        ],
    )
    assert upserted.exit_code == 0
    payload = _parse_payload(upserted.stdout)
    assert payload["ok"] is True
    assert payload["card"]["agent_id"] == "agent.research.v1"
    assert payload["skill_names"] == ["summarize", "retrieve"]
    assert payload["protocol_card"]["supportedInterfaces"][0]["url"] == "internal://a2a/research"

    listed = runner.invoke(app, ["a2a", "cards", "--json"])
    assert listed.exit_code == 0
    list_payload = _parse_payload(listed.stdout)
    items = list_payload.get("items", [])
    assert isinstance(items, list)
    assert any(
        isinstance(item, dict)
        and item.get("agent_id") == "agent.research.v1"
        and "retrieve" in (item.get("skill_names") or [])
        for item in items
    )


def test_a2a_publish_via_adk_requires_agent_card(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        [
            "a2a",
            "publish",
            "planner",
            "worker",
            "Relay task",
            "--via-adk",
            "--json",
        ],
    )
    assert result.exit_code == 1
    assert "--agent-card is required" in result.stdout


def test_a2a_publish_can_relay_via_adk_without_breaking_local_queue(test_env, monkeypatch) -> None:
    _ = test_env

    def _fake_send(self, **kwargs):  # type: ignore[no-untyped-def]
        return {"session_id": "relay_1", "event_count": 2, "response_text": "ok"}

    monkeypatch.setattr("brain.cli.a2a.ADKA2ATransport.send", _fake_send)

    published = runner.invoke(
        app,
        [
            "a2a",
            "publish",
            "planner",
            "worker",
            "Relay task",
            "--via-adk",
            "--agent-card",
            "https://example.com/agent-card.json",
            "--json",
        ],
    )
    assert published.exit_code == 0
    payload = _parse_payload(published.stdout)
    assert payload["adk_dispatch"]["ok"] is True
    assert payload["adk_dispatch"]["session_id"] == "relay_1"

    # Local queue publish remains the source of truth.
    consumed = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
    assert consumed.exit_code == 0
    consumed_payload = _parse_payload(consumed.stdout)
    assert consumed_payload["reason"] == "ok"


def test_a2a_cli_replay_dlq_requeues_and_deletes_row(test_env) -> None:
    _ = test_env
    published = runner.invoke(
        app,
        ["a2a", "publish", "planner", "worker", "Replay me", "--json"],
    )
    assert published.exit_code == 0
    source_message_id = str(_parse_payload(published.stdout)["message_id"])

    for idx, err in enumerate(("e1", "e2", "e3"), start=1):
        consumed = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
        assert consumed.exit_code == 0
        assert _parse_payload(consumed.stdout)["reason"] == "ok"
        nacked = runner.invoke(
            app,
            ["a2a", "nack", source_message_id, "--error", err, "--json"],
        )
        assert nacked.exit_code == 0
        assert _parse_payload(nacked.stdout)["ok"] is True

    dlq_before = runner.invoke(app, ["a2a", "dlq", "--json"])
    assert dlq_before.exit_code == 0
    before_payload = _parse_payload(dlq_before.stdout)
    assert int(before_payload.get("count", 0)) >= 1

    replayed = runner.invoke(
        app,
        [
            "a2a",
            "replay-dlq",
            "--message-id",
            source_message_id,
            "--to-agent",
            "worker_replay",
            "--delete",
            "--json",
        ],
    )
    assert replayed.exit_code == 0
    replay_payload = _parse_payload(replayed.stdout)
    assert replay_payload["count"] == 1
    assert replay_payload["items"][0]["source_message_id"] == source_message_id
    replayed_message_id = str(replay_payload["items"][0]["replayed_message_id"])
    assert replayed_message_id.startswith("a2a_")

    consumed_replay = runner.invoke(app, ["a2a", "consume", "worker_replay", "--json"])
    assert consumed_replay.exit_code == 0
    replay_msg = _parse_payload(consumed_replay.stdout)
    assert replay_msg["reason"] == "ok"
    assert replay_msg["message"]["message_id"] == replayed_message_id


def test_a2a_cli_task_ops_and_push_config_lifecycle(test_env) -> None:
    _ = test_env

    published = runner.invoke(
        app,
        [
            "a2a",
            "publish",
            "planner",
            "worker",
            "Investigate protocol compliance",
            "--correlation-id",
            "ctx_cli_1",
            "--json",
        ],
    )
    assert published.exit_code == 0
    publish_payload = _parse_payload(published.stdout)
    task_id = str(publish_payload["task_id"])

    fetched = runner.invoke(app, ["a2a", "get-task", task_id, "--json"])
    assert fetched.exit_code == 0
    fetched_payload = _parse_payload(fetched.stdout)
    assert fetched_payload["task"]["id"] == task_id
    assert fetched_payload["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"

    listed = runner.invoke(
        app,
        [
            "a2a",
            "list-tasks",
            "--context-id",
            "ctx_cli_1",
            "--status",
            "submitted",
            "--json",
        ],
    )
    assert listed.exit_code == 0
    listed_payload = _parse_payload(listed.stdout)
    assert listed_payload["totalSize"] >= 1
    assert any(item["id"] == task_id for item in listed_payload["tasks"])

    push_created = runner.invoke(
        app,
        [
            "a2a",
            "push-config-create",
            task_id,
            "--url",
            "https://client.example.com/a2a/webhook",
            "--token",
            "tok_123",
            "--auth-scheme",
            "Bearer",
            "--auth-credentials",
            "secret",
            "--json",
        ],
    )
    assert push_created.exit_code == 0
    push_payload = _parse_payload(push_created.stdout)
    config_id = str(push_payload["config"]["id"])

    push_listed = runner.invoke(app, ["a2a", "push-configs", task_id, "--json"])
    assert push_listed.exit_code == 0
    push_list_payload = _parse_payload(push_listed.stdout)
    assert push_list_payload["totalSize"] == 1
    assert push_list_payload["configs"][0]["id"] == config_id

    push_fetched = runner.invoke(app, ["a2a", "push-config-get", task_id, config_id, "--json"])
    assert push_fetched.exit_code == 0
    push_fetched_payload = _parse_payload(push_fetched.stdout)
    assert push_fetched_payload["config"]["authentication"]["scheme"] == "Bearer"

    canceled = runner.invoke(app, ["a2a", "cancel-task", task_id, "--json"])
    assert canceled.exit_code == 0
    canceled_payload = _parse_payload(canceled.stdout)
    assert canceled_payload["task"]["status"]["state"] == "TASK_STATE_CANCELED"

    deleted = runner.invoke(app, ["a2a", "push-config-delete", task_id, config_id, "--json"])
    assert deleted.exit_code == 0
    deleted_payload = _parse_payload(deleted.stdout)
    assert deleted_payload["ok"] is True


def test_a2a_cli_replay_dlq_dry_run_only_previews(test_env) -> None:
    _ = test_env
    published = runner.invoke(
        app,
        ["a2a", "publish", "planner", "worker", "Preview replay", "--json"],
    )
    assert published.exit_code == 0
    source_message_id = str(_parse_payload(published.stdout)["message_id"])

    for err in ("e1", "e2", "e3"):
        consumed = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
        assert consumed.exit_code == 0
        assert _parse_payload(consumed.stdout)["reason"] == "ok"
        nacked = runner.invoke(
            app,
            ["a2a", "nack", source_message_id, "--error", err, "--json"],
        )
        assert nacked.exit_code == 0

    replayed = runner.invoke(
        app,
        [
            "a2a",
            "replay-dlq",
            "--message-id",
            source_message_id,
            "--to-agent",
            "worker_replay",
            "--dry-run",
            "--json",
        ],
    )
    assert replayed.exit_code == 0
    payload = _parse_payload(replayed.stdout)
    assert payload["dry_run"] is True
    assert payload["count"] == 1
    assert payload["items"][0]["replayed_message_id"] is None
    assert payload["items"][0]["dry_run"] is True

    # No replayed message should be enqueued in dry-run.
    consumed_replay = runner.invoke(app, ["a2a", "consume", "worker_replay", "--json"])
    assert consumed_replay.exit_code == 0
    assert _parse_payload(consumed_replay.stdout)["reason"] == "empty"

    # Original DLQ row remains.
    dlq_after = runner.invoke(app, ["a2a", "dlq", "--json"])
    assert dlq_after.exit_code == 0
    after_payload = _parse_payload(dlq_after.stdout)
    assert any(
        isinstance(item, dict) and item.get("message_id") == source_message_id
        for item in (after_payload.get("items") or [])
    )


def test_a2a_cli_replay_dlq_rejects_dry_run_with_delete(test_env) -> None:
    _ = test_env
    replayed = runner.invoke(
        app,
        [
            "a2a",
            "replay-dlq",
            "--dry-run",
            "--delete",
        ],
    )
    assert replayed.exit_code == 1
    assert "--dry-run cannot be combined with --delete" in replayed.stdout


def test_a2a_cli_replay_dlq_can_filter_by_from_agent_and_task(test_env) -> None:
    _ = test_env

    def _to_dlq(from_agent: str, task: str) -> str:
        published = runner.invoke(app, ["a2a", "publish", from_agent, "worker", task, "--json"])
        assert published.exit_code == 0
        source_message_id = str(_parse_payload(published.stdout)["message_id"])
        for err in ("e1", "e2", "e3"):
            consumed = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
            assert consumed.exit_code == 0
            assert _parse_payload(consumed.stdout)["reason"] == "ok"
            nacked = runner.invoke(
                app,
                ["a2a", "nack", source_message_id, "--error", err, "--json"],
            )
            assert nacked.exit_code == 0
        return source_message_id

    target_mid = _to_dlq("planner_a", "Task A")
    _ = _to_dlq("planner_b", "Task B")

    replayed = runner.invoke(
        app,
        [
            "a2a",
            "replay-dlq",
            "--from-agent",
            "planner_a",
            "--task",
            "Task A",
            "--dry-run",
            "--limit",
            "10",
            "--json",
        ],
    )
    assert replayed.exit_code == 0
    payload = _parse_payload(replayed.stdout)
    assert payload["count"] == 1
    assert payload["filters"]["from_agent"] == "planner_a"
    assert payload["filters"]["task"] == "Task A"
    assert payload["items"][0]["source_message_id"] == target_mid


def test_a2a_cli_replay_dlq_can_filter_by_moved_window(test_env) -> None:
    _ = test_env

    def _to_dlq(task: str) -> str:
        published = runner.invoke(app, ["a2a", "publish", "planner", "worker", task, "--json"])
        assert published.exit_code == 0
        source_message_id = str(_parse_payload(published.stdout)["message_id"])
        for err in ("e1", "e2", "e3"):
            consumed = runner.invoke(app, ["a2a", "consume", "worker", "--json"])
            assert consumed.exit_code == 0
            assert _parse_payload(consumed.stdout)["reason"] == "ok"
            nacked = runner.invoke(
                app,
                ["a2a", "nack", source_message_id, "--error", err, "--json"],
            )
            assert nacked.exit_code == 0
        return source_message_id

    old_mid = _to_dlq("Old Task")
    new_mid = _to_dlq("New Task")
    old_ts = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)) as conn:
        conn.execute(
            "UPDATE a2a_dlq SET moved_at = ? WHERE message_id = ?",
            (old_ts, old_mid),
        )
        conn.commit()

    cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    recent = runner.invoke(
        app,
        ["a2a", "replay-dlq", "--moved-since", cutoff, "--dry-run", "--limit", "10", "--json"],
    )
    assert recent.exit_code == 0
    recent_payload = _parse_payload(recent.stdout)
    assert recent_payload["count"] == 1
    assert recent_payload["items"][0]["source_message_id"] == new_mid

    older = runner.invoke(
        app,
        ["a2a", "replay-dlq", "--moved-before", cutoff, "--dry-run", "--limit", "10", "--json"],
    )
    assert older.exit_code == 0
    older_payload = _parse_payload(older.stdout)
    assert older_payload["count"] == 1
    assert older_payload["items"][0]["source_message_id"] == old_mid


def test_a2a_cli_replay_dlq_rejects_invalid_moved_timestamp(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["a2a", "replay-dlq", "--moved-since", "not-a-time"])
    assert result.exit_code == 1
    assert "Invalid --moved-since timestamp" in result.stdout
