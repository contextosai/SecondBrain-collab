"""CLI tests for integration registry and inbox sync automation."""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.adapters.mcp.models import MCPCallResult
from brain.apple.models import (
    AppleMailSearchResult,
    LocalAttendee,
    LocalCalendarEvent,
    LocalMailMessage,
    LocalPerson,
    MeetingMailBundle,
)
from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for

pytestmark = [pytest.mark.integration]


runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[2]


def _settings():
    return get_settings()


def _runtime_db_path() -> Path:
    return db_path_for(StateDatabase.RUNTIME, _settings().paths.db_path)


def _payload(stdout: str) -> dict:
    data = json.loads(stdout.strip())
    assert isinstance(data, dict)
    return data


def test_ollama_status_json_smoke(monkeypatch) -> None:
    monkeypatch.setattr(
        "brain.integrations.health.ollama_status_snapshot",
        lambda: {
            "enabled": True,
            "host": "http://localhost:11434",
            "chat_model": "qwen3",
            "auth_configured": True,
            "health_reachable": True,
            "mode": "http",
            "active_embedding_backend": "MemoryEmbeddingBackend",
            "embedding_model": "memory",
            "available_models": ["qwen3"],
            "message": "Ollama daemon is reachable.",
        },
    )

    result = runner.invoke(app, ["ollama", "status", "--json"])
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    assert payload["active_embedding_backend"] == "MemoryEmbeddingBackend"
    assert payload["health_reachable"] is True


def test_stack_check_json_smoke(monkeypatch) -> None:
    monkeypatch.setattr(
        "brain.integrations.health.ollama_status_snapshot",
        lambda: {
            "enabled": True,
            "health_reachable": True,
            "mode": "http",
            "message": "Ollama daemon is reachable.",
        },
    )
    monkeypatch.setattr(
        "brain.integrations.health.n8n_status_snapshot",
        lambda: {
            "enabled": False,
            "health_reachable": False,
            "mode": "disabled",
            "message": "n8n integration is disabled.",
        },
    )
    monkeypatch.setattr(
        "brain.integrations.health.dify_status_snapshot",
        lambda: {
            "enabled": False,
            "health_reachable": False,
            "mode": "disabled",
            "message": "Dify integration is disabled.",
        },
    )

    result = runner.invoke(app, ["stack", "check", "--json"])
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    assert payload["ok"] is True
    assert payload["services"]["n8n"]["enabled"] is False


def test_check_stack_script_json_smoke(monkeypatch) -> None:
    monkeypatch.setenv("SB_N8N_ENABLED", "")
    monkeypatch.setenv("SB_DIFY_ENABLED", "")
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_stack.py"), "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout.strip()
    payload = json.loads(result.stdout)
    assert set(payload["services"]) == {"ollama", "n8n", "dify"}


def test_integrations_add_list_show_pause_resume(test_env) -> None:
    _ = test_env
    add = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "inbox_default",
            "--path",
            "01_inbox",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)
    assert added["name"] == "inbox_default"
    assert added["integration_type"] == "inbox"
    assert added["status"] == "active"

    list_result = runner.invoke(app, ["integrations", "list", "--json"])
    assert list_result.exit_code == 0
    listed = _payload(list_result.stdout)
    names = [str(item.get("name", "")) for item in listed.get("integrations", [])]
    assert "inbox_default" in names

    show = runner.invoke(app, ["integrations", "show", "inbox_default", "--json"])
    assert show.exit_code == 0
    shown = _payload(show.stdout)
    assert shown["integration_id"] == added["integration_id"]

    pause = runner.invoke(app, ["integrations", "pause", "inbox_default", "--json"])
    assert pause.exit_code == 0
    paused = _payload(pause.stdout)
    assert paused["status"] == "paused"

    resume = runner.invoke(app, ["integrations", "resume", "inbox_default", "--json"])
    assert resume.exit_code == 0
    resumed = _payload(resume.stdout)
    assert resumed["status"] == "active"


def test_integrations_sync_dry_run_and_runs(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "triage_note.md").write_text("# Note\nAction: verify rollout", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "inbox_sync",
            "--path",
            "01_inbox",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)

    sync = runner.invoke(
        app,
        [
            "integrations",
            "sync",
            "inbox_sync",
            "--dry-run",
            "--json",
        ],
    )
    assert sync.exit_code == 0
    synced = _payload(sync.stdout)
    assert synced["integration_id"] == added["integration_id"]
    assert synced["status"] == "dry_run"
    assert int(synced["total_files"]) >= 1
    assert int(synced["candidate_files"]) >= 1

    runs = runner.invoke(app, ["integrations", "runs", "inbox_sync", "--json"])
    assert runs.exit_code == 0
    run_payload = _payload(runs.stdout)
    assert int(run_payload["count"]) >= 1
    statuses = [str(item.get("status", "")) for item in run_payload.get("runs", [])]
    assert "dry_run" in statuses


def test_integrations_sync_persists_trace_id_in_event_log(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "trace_note.md").write_text("# Note\ntrace id test", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "inbox_trace_sync",
            "--path",
            "01_inbox",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)

    sync = runner.invoke(
        app,
        [
            "integrations",
            "sync",
            "inbox_trace_sync",
            "--dry-run",
            "--json",
        ],
    )
    assert sync.exit_code == 0
    synced = _payload(sync.stdout)
    assert synced["integration_id"] == added["integration_id"]

    with sqlite3.connect(_runtime_db_path()) as conn:
        row = conn.execute(
            """
            SELECT trace_id, metadata_json
            FROM events
            WHERE event_type = 'integrations.sync'
              AND session_id = ?
            ORDER BY ts DESC
            LIMIT 1
            """,
            (added["integration_id"],),
        ).fetchone()
    assert row is not None
    assert str(row[0]) == "integrations:sync:inbox_trace_sync"
    metadata = json.loads(str(row[1] or "{}"))
    assert metadata.get("trigger") == "manual"
    assert metadata.get("source") == "IntegrationService.sync_with_context"
    assert metadata.get("actor") == "user"
    assert metadata.get("permission_mode") == "plan"


def test_integrations_sync_blocked_when_paused(test_env) -> None:
    _ = test_env
    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "inbox_paused", "--paused", "--json"],
    )
    assert add.exit_code == 0

    sync = runner.invoke(app, ["integrations", "sync", "inbox_paused", "--dry-run", "--json"])
    assert sync.exit_code == 1
    assert "Integration is not active" in sync.stdout


def test_integrations_test_runs_checks_and_sync_probe(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "test_probe_note.md").write_text("# Note\ntest probe", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "inbox_test_probe", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    result = runner.invoke(
        app,
        ["integrations", "test", "inbox_test_probe", "--json"],
    )
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    assert payload.get("ok") is True
    checks = payload.get("checks", [])
    check_names = {str(item.get("name", "")) for item in checks}
    assert "status_active" in check_names
    assert "source_exists" in check_names
    assert "source_is_dir" in check_names
    sync_probe = payload.get("sync_probe", {})
    assert sync_probe.get("status") == "dry_run"


def test_integrations_test_fails_when_source_is_missing(test_env) -> None:
    _ = test_env
    add = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "inbox_missing_source",
            "--path",
            "01_inbox/missing",
            "--json",
        ],
    )
    assert add.exit_code == 0

    result = runner.invoke(
        app,
        ["integrations", "test", "inbox_missing_source", "--skip-sync", "--json"],
    )
    assert result.exit_code == 1
    payload = _payload(result.stdout)
    assert payload.get("ok") is False
    checks = {str(item.get("name", "")): bool(item.get("ok")) for item in payload.get("checks", [])}
    assert checks.get("source_exists") is False


def test_integrations_sync_all_dry_run(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "all_note.md").write_text("# Note\nAutomated sync all", encoding="utf-8")

    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "inbox_all", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    sync_all = runner.invoke(
        app,
        ["integrations", "sync-all", "--dry-run", "--json"],
    )
    assert sync_all.exit_code == 0
    payload = _payload(sync_all.stdout)
    assert int(payload["count"]) >= 1
    assert int(payload["failure_count"]) == 0


def test_integrations_watch_once_dry_run(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "watch_note.md").write_text("# Note\nWatch cycle", encoding="utf-8")
    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "inbox_watch", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    watch = runner.invoke(
        app,
        ["integrations", "watch", "--once", "--dry-run", "--json"],
    )
    assert watch.exit_code == 0
    payload = _payload(watch.stdout)
    assert int(payload["cycles"]) == 1
    last = payload.get("last", {})
    assert int(last.get("count", 0)) >= 1


def test_integrations_health_json(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "health_note.md").write_text("# Note\nHealth check", encoding="utf-8")
    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "inbox_health", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0
    sync = runner.invoke(
        app,
        ["integrations", "sync", "inbox_health", "--dry-run", "--json"],
    )
    assert sync.exit_code == 0

    health = runner.invoke(app, ["integrations", "health", "--json"])
    assert health.exit_code == 0
    payload = _payload(health.stdout)
    assert int(payload["count"]) >= 1
    assert "status_counts" in payload
    assert "latest_run_status_counts" in payload


def test_integrations_run_due_respects_interval(test_env) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "due_note.md").write_text("# Note\nDue test", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-inbox",
            "inbox_due",
            "--path",
            "01_inbox",
            "--interval-seconds",
            "3600",
            "--json",
        ],
    )
    assert add.exit_code == 0

    first_due = runner.invoke(app, ["integrations", "run-due", "--dry-run", "--json"])
    assert first_due.exit_code == 0
    first_payload = _payload(first_due.stdout)
    assert int(first_payload["target_count"]) >= 1

    second_due = runner.invoke(app, ["integrations", "run-due", "--dry-run", "--json"])
    assert second_due.exit_code == 0
    second_payload = _payload(second_due.stdout)
    assert int(second_payload["target_count"]) == 0


def test_integrations_add_github_and_sync_dry_run(test_env) -> None:
    vault = test_env["vault"]
    events = vault / "01_inbox" / "github_events.jsonl"
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "evt_1",
                        "type": "IssuesEvent",
                        "actor": {"login": "alice"},
                        "created_at": "2026-02-11T10:00:00Z",
                        "title": "Fix auth timeout",
                        "body": "Need to reduce token refresh latency.",
                        "html_url": "https://github.com/acme/platform/issues/1",
                    }
                ),
                json.dumps(
                    {
                        "id": "evt_2",
                        "type": "PullRequestEvent",
                        "actor": {"login": "bob"},
                        "created_at": "2026-02-11T11:00:00Z",
                        "title": "Refactor session store",
                        "body": "Moves DB calls into service layer.",
                        "html_url": "https://github.com/acme/platform/pull/2",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_local",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_events.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)
    assert added["integration_type"] == "github"
    assert added["config"]["repo"] == "acme/platform"

    sync = runner.invoke(
        app,
        ["integrations", "sync", "github_local", "--dry-run", "--json"],
    )
    assert sync.exit_code == 0
    synced = _payload(sync.stdout)
    assert synced["status"] == "dry_run"
    assert int(synced["total_files"]) == 2
    assert int(synced["candidate_files"]) == 2


def test_integrations_sync_github_materializes_markdown(test_env) -> None:
    vault = test_env["vault"]
    events = vault / "01_inbox" / "github_sync_events.jsonl"
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text(
        json.dumps(
            {
                "id": "evt_sync_1",
                "type": "IssueCommentEvent",
                "actor": {"login": "carol"},
                "created_at": "2026-02-11T12:00:00Z",
                "title": "Comment on rollout",
                "body": "Can we delay until after load test?",
                "html_url": "https://github.com/acme/platform/issues/3#issuecomment-1",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_sync",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_sync_events.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0

    sync = runner.invoke(
        app,
        ["integrations", "sync", "github_sync", "--json"],
    )
    assert sync.exit_code == 0
    payload = _payload(sync.stdout)
    assert payload["status"] == "completed"
    assert int(payload["total_files"]) == 1
    repo_dir = vault / "02_sources" / "github" / "acme_platform"
    event_file = repo_dir / "evt_sync_1.md"
    assert event_file.exists()
    text = event_file.read_text(encoding="utf-8")
    assert "source: github" in text
    assert "Comment on rollout" in text


def test_integrations_sync_github_uses_checkpoint_and_reset_cursor(test_env) -> None:
    vault = test_env["vault"]
    events = vault / "01_inbox" / "github_checkpoint_events.jsonl"
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text(
        json.dumps(
            {
                "id": "evt_ck_1",
                "type": "IssuesEvent",
                "actor": {"login": "dave"},
                "title": "Initial event",
                "body": "First line",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_checkpoint",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_checkpoint_events.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0

    first = runner.invoke(app, ["integrations", "sync", "github_checkpoint", "--json"])
    assert first.exit_code == 0
    first_payload = _payload(first.stdout)
    assert int(first_payload["total_files"]) == 1
    assert int(first_payload["candidate_files"]) == 1

    second = runner.invoke(app, ["integrations", "sync", "github_checkpoint", "--json"])
    assert second.exit_code == 0
    second_payload = _payload(second.stdout)
    assert int(second_payload["total_files"]) == 0
    assert int(second_payload["candidate_files"]) == 0

    events.write_text(
        events.read_text(encoding="utf-8")
        + json.dumps(
            {
                "id": "evt_ck_2",
                "type": "IssueCommentEvent",
                "actor": {"login": "erin"},
                "title": "Follow-up event",
                "body": "Second line",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    third = runner.invoke(app, ["integrations", "sync", "github_checkpoint", "--json"])
    assert third.exit_code == 0
    third_payload = _payload(third.stdout)
    assert int(third_payload["total_files"]) == 1
    assert int(third_payload["candidate_files"]) == 1

    reset = runner.invoke(
        app,
        ["integrations", "reset-cursor", "github_checkpoint", "--line", "0", "--json"],
    )
    assert reset.exit_code == 0
    reset_payload = _payload(reset.stdout)
    assert int(reset_payload["config"].get("cursor_line", -1)) == 0

    replay = runner.invoke(
        app, ["integrations", "sync", "github_checkpoint", "--dry-run", "--json"]
    )
    assert replay.exit_code == 0
    replay_payload = _payload(replay.stdout)
    assert int(replay_payload["total_files"]) == 2


def test_integrations_add_mcp_and_sync_dry_run(monkeypatch, test_env) -> None:
    vault = test_env["vault"]

    class FakeHost:
        def call_tool(self, *, server: str, tool_name: str, arguments: dict):
            assert server == "demo"
            assert tool_name == "pull_updates"
            assert arguments == {"project": "acme"}
            return MCPCallResult(
                ok=True,
                output={
                    "records": [
                        {"id": "mcp_1", "title": "Record one", "body": "Body one"},
                        {"id": "mcp_2", "title": "Record two", "body": "Body two"},
                    ]
                },
            )

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_mcp_host",
        lambda self: FakeHost(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-mcp",
            "mcp_pull",
            "--server",
            "demo",
            "--tool",
            "pull_updates",
            "--args-json",
            '{"project":"acme"}',
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)
    assert added["integration_type"] == "mcp"
    assert added["config"]["server"] == "demo"
    assert added["config"]["tool"] == "pull_updates"

    sync = runner.invoke(
        app,
        ["integrations", "sync", "mcp_pull", "--dry-run", "--json"],
    )
    assert sync.exit_code == 0
    payload = _payload(sync.stdout)
    assert payload["status"] == "dry_run"
    assert int(payload["total_files"]) == 2
    assert int(payload["candidate_files"]) == 2

    target_dir = vault / "02_sources" / "mcp" / "demo_pull_updates"
    assert not target_dir.exists()


def test_integrations_add_mcp_preset_and_sync_dry_run(monkeypatch, test_env) -> None:
    vault = test_env["vault"]

    class FakeHost:
        def call_tool(self, *, server: str, tool_name: str, arguments: dict):
            assert server == "github_remote"
            assert tool_name == "search_issues"
            assert arguments == {"query": "repo:acme/platform is:open"}
            return MCPCallResult(
                ok=True,
                output={
                    "items": [
                        {
                            "id": "issue_1",
                            "title": "Open incident",
                            "body": "Track rollout drift.",
                            "updatedAt": "2026-03-16T10:00:00Z",
                            "url": "https://github.com/acme/platform/issues/1",
                        }
                    ]
                },
            )

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_mcp_host",
        lambda self: FakeHost(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-mcp-preset",
            "github_incidents",
            "--preset",
            "github",
            "--tool",
            "search_issues",
            "--args-json",
            '{"query":"repo:acme/platform is:open"}',
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)
    assert added["integration_type"] == "mcp"
    assert added["config"]["preset"] == "github"
    assert added["config"]["server"] == "github_remote"
    assert added["config"]["record_path"] == "items"
    assert added["config"]["output_dir"] == "02_sources/mcp/github"

    sync = runner.invoke(
        app,
        ["integrations", "sync", "github_incidents", "--dry-run", "--json"],
    )
    assert sync.exit_code == 0
    payload = _payload(sync.stdout)
    assert payload["status"] == "dry_run"
    assert int(payload["total_files"]) == 1
    assert int(payload["candidate_files"]) == 1

    target_dir = vault / "02_sources" / "mcp" / "github" / "github_remote_search_issues"
    assert not target_dir.exists()


def test_integrations_add_mcp_preset_rejects_unknown_preset(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        [
            "integrations",
            "add-mcp-preset",
            "bad_preset",
            "--preset",
            "unknown",
            "--tool",
            "list_items",
            "--json",
        ],
    )
    assert result.exit_code == 1
    assert "Unknown --preset" in result.stdout


def test_integrations_sync_mcp_uses_cursor_checkpoint(monkeypatch, test_env) -> None:
    vault = test_env["vault"]
    calls: list[dict] = []

    class FakeHost:
        def call_tool(self, *, server: str, tool_name: str, arguments: dict):
            calls.append({"server": server, "tool": tool_name, "arguments": dict(arguments)})
            cursor = arguments.get("since")
            if cursor == "cursor_1":
                return MCPCallResult(
                    ok=True,
                    output={
                        "records": [
                            {"id": "mcp_2", "title": "Record two", "body": "Body two"},
                        ],
                        "next_cursor": "cursor_2",
                    },
                )
            return MCPCallResult(
                ok=True,
                output={
                    "records": [
                        {"id": "mcp_1", "title": "Record one", "body": "Body one"},
                    ],
                    "next_cursor": "cursor_1",
                },
            )

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_mcp_host",
        lambda self: FakeHost(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-mcp",
            "mcp_cursor",
            "--server",
            "demo",
            "--tool",
            "pull_updates",
            "--args-json",
            '{"project":"acme"}',
            "--cursor-arg",
            "since",
            "--cursor-field",
            "next_cursor",
            "--json",
        ],
    )
    assert add.exit_code == 0

    first = runner.invoke(app, ["integrations", "sync", "mcp_cursor", "--json"])
    assert first.exit_code == 0
    first_payload = _payload(first.stdout)
    assert first_payload["status"] == "completed"
    assert int(first_payload["total_files"]) == 1
    assert int(first_payload["candidate_files"]) == 1

    second = runner.invoke(app, ["integrations", "sync", "mcp_cursor", "--json"])
    assert second.exit_code == 0
    second_payload = _payload(second.stdout)
    assert second_payload["status"] == "completed"
    assert int(second_payload["total_files"]) == 1
    assert int(second_payload["candidate_files"]) == 1

    assert len(calls) == 2
    assert calls[0]["arguments"] == {"project": "acme"}
    assert calls[1]["arguments"] == {"project": "acme", "since": "cursor_1"}

    show = runner.invoke(app, ["integrations", "show", "mcp_cursor", "--json"])
    assert show.exit_code == 0
    shown = _payload(show.stdout)
    assert shown["config"].get("cursor_value") == "cursor_2"

    target_dir = vault / "02_sources" / "mcp" / "demo_pull_updates"
    assert (target_dir / "mcp_1.md").exists()
    assert (target_dir / "mcp_2.md").exists()


def test_integrations_add_outlook_mail_and_sync_dry_run(monkeypatch, test_env) -> None:
    class FakeHost:
        def call_tool(self, *, server: str, tool_name: str, arguments: dict):
            assert server == "test-stub"
            if tool_name == "mcp_MailTools_graph_mail_searchMessages":
                assert arguments["requests"][0]["query"]["queryString"] == "project x"
                return MCPCallResult(
                    ok=True,
                    output={
                        "value": [
                            {
                                "hitsContainers": [
                                    {
                                        "hits": [
                                            {
                                                "resource": {
                                                    "id": "msg_1",
                                                    "subject": "Need follow-up",
                                                    "bodyPreview": "Action from Outlook",
                                                    "receivedDateTime": "2026-03-08T10:00:00Z",
                                                    "categories": ["SecondBrain", "FollowUp"],
                                                    "flag": {"flagStatus": "flagged"},
                                                    "from": {
                                                        "emailAddress": {
                                                            "address": "owner@example.com",
                                                            "name": "Owner",
                                                        }
                                                    },
                                                }
                                            },
                                            {
                                                "resource": {
                                                    "id": "msg_2",
                                                    "subject": "Ignore me",
                                                    "bodyPreview": "Not flagged",
                                                    "receivedDateTime": "2026-03-08T11:00:00Z",
                                                    "categories": ["Random"],
                                                    "flag": {"flagStatus": "notFlagged"},
                                                }
                                            },
                                        ]
                                    }
                                ]
                            }
                        ]
                    },
                )
            return MCPCallResult(ok=False, error_code="MCP_TOOL_MISSING", error_message="not used")

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_mcp_host",
        lambda self: FakeHost(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-outlook-mail",
            "outlook_flagged",
            "--server",
            "test-stub",
            "--query",
            "project x",
            "--category",
            "SecondBrain",
            "--flagged-only",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)
    assert added["integration_type"] == "outlook_mail"
    assert added["config"]["server"] == "test-stub"
    assert added["config"]["flagged_only"] is True
    assert added["config"]["categories"] == ["SecondBrain"]

    sync = runner.invoke(
        app,
        ["integrations", "sync", "outlook_flagged", "--dry-run", "--json"],
    )
    assert sync.exit_code == 0
    payload = _payload(sync.stdout)
    assert payload["status"] == "dry_run"
    assert int(payload["total_files"]) == 1
    assert int(payload["candidate_files"]) == 1


def test_integrations_sync_outlook_mail_materializes_markdown(monkeypatch, test_env) -> None:
    vault = test_env["vault"]

    class FakeHost:
        def call_tool(self, *, server: str, tool_name: str, arguments: dict):
            assert server == "test-stub"
            if tool_name == "mcp_MailTools_graph_mail_searchMessages":
                return MCPCallResult(
                    ok=True,
                    output={
                        "value": [
                            {
                                "hitsContainers": [
                                    {
                                        "hits": [
                                            {
                                                "resource": {
                                                    "id": "msg_sync_1",
                                                    "subject": "Architecture review",
                                                    "bodyPreview": "Please pull this into SecondBrain.",  # noqa: E501
                                                    "body": {"content": "Full email body"},
                                                    "receivedDateTime": "2026-03-08T12:00:00Z",
                                                    "categories": ["SecondBrain"],
                                                    "flag": {"flagStatus": "flagged"},
                                                    "webLink": "https://outlook.office.com/mail/message/1",
                                                    "from": {
                                                        "emailAddress": {
                                                            "address": "pm@example.com",
                                                            "name": "PM",
                                                        }
                                                    },
                                                }
                                            }
                                        ]
                                    }
                                ]
                            }
                        ]
                    },
                )
            return MCPCallResult(ok=False, error_code="MCP_TOOL_MISSING", error_message="not used")

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_mcp_host",
        lambda self: FakeHost(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-outlook-mail",
            "outlook_sync",
            "--server",
            "test-stub",
            "--query",
            "architecture",
            "--category",
            "SecondBrain",
            "--json",
        ],
    )
    assert add.exit_code == 0

    sync = runner.invoke(app, ["integrations", "sync", "outlook_sync", "--json"])
    assert sync.exit_code == 0
    payload = _payload(sync.stdout)
    assert payload["status"] == "completed"
    assert int(payload["total_files"]) == 1

    target_dir = vault / "02_sources" / "outlook_mail" / "outlook_sync"
    note_path = target_dir / "msg_sync_1.md"
    assert note_path.exists()
    text = note_path.read_text(encoding="utf-8")
    assert "source: outlook_mail" in text
    assert "Architecture review" in text
    assert "SecondBrain" in text
    assert "## Raw Message" in text


def test_integrations_test_outlook_mail_checks(monkeypatch, test_env) -> None:
    class FakeHost:
        def call_tool(self, *, server: str, tool_name: str, arguments: dict):
            return MCPCallResult(ok=True, output={"value": []})

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_mcp_host",
        lambda self: FakeHost(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-outlook-mail",
            "outlook_test",
            "--server",
            "test-stub",
            "--query",
            "follow up",
            "--json",
        ],
    )
    assert add.exit_code == 0

    result = runner.invoke(app, ["integrations", "test", "outlook_test", "--json"])
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    assert payload.get("ok") is True
    checks = {str(item.get("name", "")): bool(item.get("ok")) for item in payload.get("checks", [])}
    assert checks.get("status_active") is True
    assert checks.get("server_present") is True
    assert checks.get("server_configured") is True
    assert checks.get("selector_present") is True


def test_integrations_sync_apple_flagged_mail_dry_run(monkeypatch, test_env) -> None:
    settings = _settings()
    settings.apple.enabled = True

    class FakeAppleService:
        def find_flagged_mail(
            self, *, days: int, account: str | None, mailbox: str | None, limit: int
        ):
            assert days == 7
            assert account == "Work Exchange"
            assert mailbox == "Inbox"
            assert limit == 5
            return AppleMailSearchResult(
                provider="native",
                messages=[
                    LocalMailMessage(
                        message_id="msg_apple_1",
                        stable_ref="Work Exchange/Inbox/msg_apple_1",
                        account_name="Work Exchange",
                        mailbox="Inbox",
                        subject="Flagged prep",
                        sender=LocalPerson(email="pm@example.com"),
                        received_at=datetime(2026, 3, 9, tzinfo=UTC),
                        flagged=True,
                        source_mode="native",
                    )
                ],
            )

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_apple_service",
        lambda self: FakeAppleService(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-apple-flagged-mail",
            "apple_flagged",
            "--account",
            "Work Exchange",
            "--mailbox",
            "Inbox",
            "--days",
            "7",
            "--max-results",
            "5",
            "--project",
            "secondbrain",
            "--tag",
            "triage",
            "--json",
        ],
    )
    assert add.exit_code == 0
    added = _payload(add.stdout)
    assert added["integration_type"] == "apple_flagged_mail"
    assert added["config"]["days"] == 7
    assert added["config"]["only_new"] is True

    sync = runner.invoke(app, ["integrations", "sync", "apple_flagged", "--dry-run", "--json"])
    assert sync.exit_code == 0
    payload = _payload(sync.stdout)
    assert payload["status"] == "dry_run"
    assert int(payload["total_files"]) == 1
    assert int(payload["candidate_files"]) == 1
    assert payload["path"] == "apple://mail/flagged"


def test_integrations_sync_apple_flagged_mail_only_new_skips_seen_refs(
    monkeypatch, test_env
) -> None:
    settings = _settings()
    settings.apple.enabled = True

    class FakeAppleService:
        def find_flagged_mail(
            self, *, days: int, account: str | None, mailbox: str | None, limit: int
        ):
            return AppleMailSearchResult(
                provider="native",
                messages=[
                    LocalMailMessage(
                        message_id="msg_apple_1",
                        stable_ref="Work Exchange/Inbox/msg_apple_1",
                        account_name="Work Exchange",
                        mailbox="Inbox",
                        subject="Flagged prep",
                        sender=LocalPerson(email="pm@example.com"),
                        received_at=datetime(2026, 3, 9, tzinfo=UTC),
                        flagged=True,
                        body_preview="prep",
                        source_mode="native",
                    )
                ],
            )

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_apple_service",
        lambda self: FakeAppleService(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-apple-flagged-mail",
            "apple_flagged_incremental",
            "--days",
            "7",
            "--json",
        ],
    )
    assert add.exit_code == 0

    first = runner.invoke(app, ["integrations", "sync", "apple_flagged_incremental", "--json"])
    assert first.exit_code == 0
    first_payload = _payload(first.stdout)
    assert int(first_payload["candidate_files"]) == 1
    assert int(first_payload["indexed_count"]) == 1

    second = runner.invoke(app, ["integrations", "sync", "apple_flagged_incremental", "--json"])
    assert second.exit_code == 0
    second_payload = _payload(second.stdout)
    assert int(second_payload["total_files"]) == 1
    assert int(second_payload["candidate_files"]) == 0
    assert int(second_payload["skipped_count"]) == 1

    forced = runner.invoke(
        app, ["integrations", "sync", "apple_flagged_incremental", "--force", "--json"]
    )
    assert forced.exit_code == 0
    forced_payload = _payload(forced.stdout)
    assert int(forced_payload["candidate_files"]) == 1


def test_integrations_sync_apple_next_meeting_context_materializes_vault_note(
    monkeypatch, test_env
) -> None:
    settings = _settings()
    settings.apple.enabled = True
    vault = test_env["vault"]

    class FakeAppleService:
        def get_next_meeting_and_related_unread_emails(self):
            event = LocalCalendarEvent(
                event_id="evt_apple_1",
                stable_ref="Work/evt_apple_1",
                calendar_name="Work",
                title="Architecture sync",
                start_at=datetime.now(UTC) + timedelta(hours=1),
                attendees=[LocalAttendee(person=LocalPerson(email="pm@example.com"))],
                source_mode="native",
            )
            message = LocalMailMessage(
                message_id="msg_apple_1",
                stable_ref="Work Exchange/Inbox/msg_apple_1",
                account_name="Work Exchange",
                mailbox="Inbox",
                subject="Prep note",
                sender=LocalPerson(email="pm@example.com"),
                received_at=datetime.now(UTC),
                unread=True,
                body_preview="Bring rollout notes",
                source_mode="native",
            )
            return MeetingMailBundle(
                provider="native",
                event=event,
                attendee_emails=["pm@example.com"],
                unread_messages=[message],
                summary="Next meeting found.",
            )

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_apple_service",
        lambda self: FakeAppleService(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-apple-next-meeting",
            "apple_meeting_ctx",
            "--project",
            "secondbrain",
            "--tag",
            "meeting",
            "--json",
        ],
    )
    assert add.exit_code == 0

    sync = runner.invoke(app, ["integrations", "sync", "apple_meeting_ctx", "--json"])
    assert sync.exit_code == 0
    payload = _payload(sync.stdout)
    assert payload["status"] == "completed"
    assert int(payload["total_files"]) == 1

    notes = list(vault.rglob("*.md"))
    assert notes, "expected meeting context note to be written into the vault"
    text = "\n".join(path.read_text(encoding="utf-8", errors="ignore") for path in notes)
    assert "Pre-meeting context: Architecture sync" in text


def test_integrations_test_apple_flagged_mail_checks(monkeypatch, test_env) -> None:
    settings = _settings()
    settings.apple.enabled = True

    class FakeAppleService:
        def find_flagged_mail(
            self, *, days: int, account: str | None, mailbox: str | None, limit: int
        ):
            return AppleMailSearchResult(provider="native", messages=[])

    monkeypatch.setattr(
        "brain.integrations.service.IntegrationService._build_apple_service",
        lambda self: FakeAppleService(),
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-apple-flagged-mail",
            "apple_flagged_test",
            "--days",
            "7",
            "--json",
        ],
    )
    assert add.exit_code == 0

    result = runner.invoke(app, ["integrations", "test", "apple_flagged_test", "--json"])
    assert result.exit_code == 0
    payload = _payload(result.stdout)
    checks = {str(item.get("name", "")): bool(item.get("ok")) for item in payload.get("checks", [])}
    assert checks.get("status_active") is True
    assert checks.get("apple_enabled") is True
    assert checks.get("days_valid") is True
    assert checks.get("limit_valid") is True
    assert checks.get("only_new_configured") is True


def test_integrations_github_poll_appends_new_events_only(monkeypatch, test_env) -> None:
    vault = test_env["vault"]
    events = vault / "01_inbox" / "github_polled.jsonl"
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text("", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_polled",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_polled.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0

    def fake_fetch(*, repo: str, limit: int, token_env: str):
        assert repo == "acme/platform"
        assert limit == 30
        assert token_env == "GITHUB_TOKEN"
        return [
            {"id": "evt_polled_2", "type": "PullRequestEvent", "title": "Second"},
            {"id": "evt_polled_1", "type": "IssuesEvent", "title": "First"},
        ]

    monkeypatch.setattr("brain.integrations.service._fetch_github_events", fake_fetch)

    first = runner.invoke(
        app,
        [
            "integrations",
            "github-poll",
            "github_polled",
            "--no-sync-after-poll",
            "--json",
        ],
    )
    assert first.exit_code == 0
    first_payload = _payload(first.stdout)
    assert int(first_payload["fetched_count"]) == 2
    assert int(first_payload["appended_count"]) == 2
    lines_after_first = [
        line for line in events.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(lines_after_first) == 2

    second = runner.invoke(
        app,
        [
            "integrations",
            "github-poll",
            "github_polled",
            "--no-sync-after-poll",
            "--json",
        ],
    )
    assert second.exit_code == 0
    second_payload = _payload(second.stdout)
    assert int(second_payload["fetched_count"]) == 2
    assert int(second_payload["appended_count"]) == 0
    lines_after_second = [
        line for line in events.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(lines_after_second) == 2


def test_integrations_github_backfill_dry_run(monkeypatch, test_env) -> None:
    vault = test_env["vault"]
    events = vault / "01_inbox" / "github_backfill.jsonl"
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text("", encoding="utf-8")

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_backfill",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_backfill.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0

    def fake_backfill_fetch(*, repo: str, resource: str, state: str, limit: int, token_env: str):
        assert repo == "acme/platform"
        assert state == "all"
        assert limit == 100
        assert token_env == "GITHUB_TOKEN"
        if resource == "issues":
            return [
                {
                    "id": 101,
                    "number": 5,
                    "title": "Issue A",
                    "body": "Issue body",
                    "updated_at": "2026-02-11T10:00:00Z",
                    "user": {"login": "alice"},
                }
            ]
        return [
            {
                "id": 201,
                "number": 7,
                "title": "PR A",
                "body": "PR body",
                "updated_at": "2026-02-11T11:00:00Z",
                "user": {"login": "bob"},
            }
        ]

    monkeypatch.setattr(
        "brain.integrations.service._fetch_github_backfill_items", fake_backfill_fetch
    )

    backfill = runner.invoke(
        app,
        [
            "integrations",
            "github-backfill",
            "github_backfill",
            "--kind",
            "both",
            "--no-sync-after-backfill",
            "--dry-run",
            "--json",
        ],
    )
    assert backfill.exit_code == 0
    payload = _payload(backfill.stdout)
    assert payload["kind"] == "both"
    assert int(payload["appended_count"]) == 2
    assert int(payload["fetched_counts"]["issues"]) == 1
    assert int(payload["fetched_counts"]["pulls"]) == 1
    assert events.read_text(encoding="utf-8") == ""


def test_integrations_github_backfill_checkpoint_incremental(monkeypatch, test_env) -> None:
    vault = test_env["vault"]
    events = vault / "01_inbox" / "github_backfill_incremental.jsonl"
    events.parent.mkdir(parents=True, exist_ok=True)
    events.write_text("", encoding="utf-8")
    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_backfill_incremental",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_backfill_incremental.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0

    state = {"round": 1}

    def fake_backfill_fetch(*, repo: str, resource: str, state: str, limit: int, token_env: str):
        _ = (repo, state, limit, token_env)
        if resource == "issues":
            if state_store["round"] == 1:
                return [
                    {
                        "id": 301,
                        "number": 9,
                        "title": "Issue first",
                        "updated_at": "2026-02-11T10:00:00Z",
                        "user": {"login": "zoe"},
                    }
                ]
            return [
                {
                    "id": 302,
                    "number": 10,
                    "title": "Issue second",
                    "updated_at": "2026-02-11T12:00:00Z",
                    "user": {"login": "zoe"},
                },
                {
                    "id": 301,
                    "number": 9,
                    "title": "Issue first",
                    "updated_at": "2026-02-11T10:00:00Z",
                    "user": {"login": "zoe"},
                },
            ]
        return []

    state_store = state
    monkeypatch.setattr(
        "brain.integrations.service._fetch_github_backfill_items", fake_backfill_fetch
    )

    first = runner.invoke(
        app,
        [
            "integrations",
            "github-backfill",
            "github_backfill_incremental",
            "--kind",
            "issues",
            "--no-sync-after-backfill",
            "--json",
        ],
    )
    assert first.exit_code == 0
    first_payload = _payload(first.stdout)
    assert int(first_payload["appended_count"]) == 1

    second = runner.invoke(
        app,
        [
            "integrations",
            "github-backfill",
            "github_backfill_incremental",
            "--kind",
            "issues",
            "--no-sync-after-backfill",
            "--json",
        ],
    )
    assert second.exit_code == 0
    second_payload = _payload(second.stdout)
    assert int(second_payload["appended_count"]) == 0

    state_store["round"] = 2
    third = runner.invoke(
        app,
        [
            "integrations",
            "github-backfill",
            "github_backfill_incremental",
            "--kind",
            "issues",
            "--no-sync-after-backfill",
            "--json",
        ],
    )
    assert third.exit_code == 0
    third_payload = _payload(third.stdout)
    assert int(third_payload["appended_count"]) == 1
    lines = [line for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2


def test_integrations_github_webhook_ingests_payload_file(monkeypatch, test_env) -> None:
    vault = test_env["vault"]
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    events = vault / "01_inbox" / "github_webhook.jsonl"
    payload_path = vault / "01_inbox" / "webhook_payload.json"
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    payload_path.write_text(
        json.dumps(
            {
                "action": "opened",
                "issue": {"title": "Webhook issue", "body": "from webhook"},
                "repository": {"full_name": "acme/platform"},
            }
        ),
        encoding="utf-8",
    )

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_webhook",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_webhook.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0

    ingest = runner.invoke(
        app,
        [
            "integrations",
            "github-webhook",
            "github_webhook",
            "--payload-file",
            str(payload_path),
            "--event-type",
            "issues",
            "--delivery-id",
            "delivery_1",
            "--no-sync-after-ingest",
            "--json",
        ],
    )
    assert ingest.exit_code == 0
    payload = _payload(ingest.stdout)
    assert payload["event_type"] == "issues"
    assert payload["delivery_id"] == "delivery_1"
    assert payload["appended"] is True
    lines = [line for line in events.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row.get("delivery_id") == "delivery_1"
    assert row.get("event_type") == "issues"
    assert row.get("id") == "delivery_1"

    again = runner.invoke(
        app,
        [
            "integrations",
            "github-webhook",
            "github_webhook",
            "--payload-file",
            str(payload_path),
            "--event-type",
            "issues",
            "--delivery-id",
            "delivery_1",
            "--no-sync-after-ingest",
            "--json",
        ],
    )
    assert again.exit_code == 0
    again_payload = _payload(again.stdout)
    assert again_payload["duplicate_delivery"] is True
    assert again_payload["appended"] is False
    lines_after_again = [
        line for line in events.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(lines_after_again) == 1


def test_integrations_github_webhook_signature_validation(monkeypatch, test_env) -> None:
    vault = test_env["vault"]
    secret = "supersecret"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    payload_path = vault / "01_inbox" / "webhook_signed_payload.json"
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(
        {
            "action": "created",
            "comment": {"body": "signed webhook"},
            "repository": {"full_name": "acme/platform"},
        }
    ).encode("utf-8")
    payload_path.write_bytes(body)
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    signature = f"sha256={digest}"

    add = runner.invoke(
        app,
        [
            "integrations",
            "add-github",
            "github_signed",
            "--repo",
            "acme/platform",
            "--events-file",
            "01_inbox/github_signed.jsonl",
            "--json",
        ],
    )
    assert add.exit_code == 0

    ok = runner.invoke(
        app,
        [
            "integrations",
            "github-webhook",
            "github_signed",
            "--payload-file",
            str(payload_path),
            "--event-type",
            "issue_comment",
            "--signature",
            signature,
            "--dry-run",
            "--json",
        ],
    )
    assert ok.exit_code == 0
    ok_payload = _payload(ok.stdout)
    assert ok_payload["verified_signature"] is True

    bad = runner.invoke(
        app,
        [
            "integrations",
            "github-webhook",
            "github_signed",
            "--payload-file",
            str(payload_path),
            "--event-type",
            "issue_comment",
            "--signature",
            "sha256=deadbeef",
            "--dry-run",
            "--json",
        ],
    )
    assert bad.exit_code == 1
    assert "signature verification failed" in bad.stdout.lower()


def test_integrations_daemon_once_dry_run_with_pid_file(test_env, tmp_path) -> None:
    vault = test_env["vault"]
    inbox = vault / "01_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "daemon_note.md").write_text("# Note\nDaemon cycle", encoding="utf-8")
    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "inbox_daemon", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0

    pid_file = tmp_path / "integrations-daemon.pid"
    daemon = runner.invoke(
        app,
        [
            "integrations",
            "daemon",
            "--once",
            "--dry-run",
            "--pid-file",
            str(pid_file),
            "--json",
        ],
    )
    assert daemon.exit_code == 0
    payload = _payload(daemon.stdout)
    assert int(payload["cycles"]) == 1
    assert pid_file.exists() is False


def test_integrations_health_threshold_exit_nonzero(test_env) -> None:
    _ = test_env
    add = runner.invoke(
        app,
        ["integrations", "add-inbox", "inbox_stale", "--path", "01_inbox", "--json"],
    )
    assert add.exit_code == 0
    health = runner.invoke(
        app,
        ["integrations", "health", "--max-stale-24h", "0", "--json"],
    )
    assert health.exit_code == 1
    payload = _payload(health.stdout)
    thresholds = payload.get("thresholds", {})
    assert thresholds.get("stale_breach") is True
