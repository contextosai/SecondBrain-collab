"""Tests for MCP feedback attribution, ablations, and report generation."""

from __future__ import annotations

import json

from brain.cli import app
from brain.mcp import (
    CanonicalCapability,
    CapabilityKind,
)

from tests.mcp.helpers import event_log, mcp_service, runner, settings


def _configure_server(settings) -> None:
    settings.control_plane.mcp_servers = [
        {
            "name": "notes",
            "transport": "remote_http",
            "url": "https://example.com/mcp",
            "enabled": True,
        }
    ]


def test_feedback_record_auto_attributes_session_tool_calls_and_boosts_scores(test_env):
    _ = test_env
    configured = settings()
    _configure_server(configured)
    log = event_log(configured)
    log.log_tool_call(
        session_id="chat_mcp_feedback",
        tool_name="mcp:notes:search_notes",
        tool_args_json="{}",
        tool_result_json='{"ok": true}',
        status="completed",
        latency_ms=80,
    )
    log.log_event(
        event_type="mcp.tool.called",
        actor="system",
        session_id="chat_mcp_feedback",
        inputs={"server_id": "notes", "capability_name": "search_notes"},
        outputs={"retry_count_used": 0},
        status="completed",
        latency_ms=80,
        metadata={"server_id": "notes", "capability_name": "search_notes", "kind": "tool"},
    )
    service = mcp_service(configured, event_log=log)

    feedback = service.record_feedback(
        session_id="chat_mcp_feedback",
        task="find the incident note",
        success=True,
        notes="helpful result",
    )
    scores = service.capability_scores()

    assert feedback.used_capabilities == ("notes:search_notes",)
    assert scores
    assert scores[0].stats is not None
    assert scores[0].stats.positive_feedback_count == 1


def test_eval_ablation_detects_high_value_capability(test_env, monkeypatch, temp_dir):
    _ = test_env
    configured = settings()
    _configure_server(configured)
    service = mcp_service(configured)
    monkeypatch.setattr(
        service,
        "expose_capabilities",
        lambda **kwargs: type(
            "_Exposure",
            (),
            {
                "selected": (
                    CanonicalCapability(
                        provider="notes",
                        server_id="notes",
                        name="search_notes",
                        kind=CapabilityKind.TOOL,
                        description="Search notes",
                    ),
                ),
                "excluded": (),
            },
        )(),
    )
    path = temp_dir / "mcp_eval_feedback.json"
    path.write_text(
        json.dumps(
            [
                {
                    "name": "need_notes",
                    "task": "look up note",
                    "agent_profile": "research",
                    "expected_capability": "search_notes",
                }
            ]
        ),
        encoding="utf-8",
    )

    run = service.run_eval(
        suite="feedback",
        scenario_path=str(path),
        ablate_capability="notes:search_notes",
    )

    assert run.summary["ablation_hits"] == 1
    assert run.results[0].variants["ablated"] is False


def test_snapshot_report_writes_files(test_env):
    _ = test_env
    configured = settings()
    _configure_server(configured)
    service = mcp_service(configured)

    snapshot = service.snapshot_report(write=True)

    assert snapshot.json_path
    assert snapshot.markdown_path


def test_cli_feedback_and_report_commands(test_env, monkeypatch):
    _ = test_env

    class _Feedback:
        def to_dict(self):
            return {
                "feedback_id": "fb1",
                "session_id": "chat_mcp_feedback",
                "task": "find notes",
                "success": True,
                "used_capabilities": ["notes:search_notes"],
            }

    class _Snapshot:
        def to_dict(self):
            return {"json_path": "/tmp/mcp_snapshot.json", "markdown_path": "/tmp/mcp_snapshot.md"}

    class _FakeService:
        def record_feedback(self, **kwargs):
            _ = kwargs
            return _Feedback()

        def recent_feedback(self, *, limit=20):
            _ = limit
            return [_Feedback().to_dict()]

        def snapshot_report(self, *, write=True):
            _ = write
            return _Snapshot()

        def latest_snapshot(self):
            return {"json_path": "/tmp/mcp_snapshot.json", "markdown_path": "/tmp/mcp_snapshot.md"}

    monkeypatch.setattr("brain.cli.mcp.get_mcp_service", lambda: _FakeService())

    record = runner.invoke(
        app,
        [
            "mcp",
            "feedback",
            "record",
            "--session-id",
            "chat_mcp_feedback",
            "--task",
            "find notes",
            "--success",
            "--json",
        ],
    )
    assert record.exit_code == 0
    assert '"feedback_id": "fb1"' in record.stdout

    recent = runner.invoke(app, ["mcp", "feedback", "recent", "--json"])
    assert recent.exit_code == 0

    snapshot = runner.invoke(app, ["mcp", "report", "snapshot", "--json"])
    assert snapshot.exit_code == 0

    latest = runner.invoke(app, ["mcp", "report", "latest", "--json"])
    assert latest.exit_code == 0
