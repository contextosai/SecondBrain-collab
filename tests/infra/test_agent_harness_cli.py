"""CLI coverage for agent-harness operator commands."""

from __future__ import annotations
import pytest

import json
import sqlite3

from typer.testing import CliRunner

from brain.agent_harness import AgentRunTraceStore
from brain.cli import app
from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _json(stdout: str) -> dict:
    raw = stdout.strip()
    if not raw.startswith("{"):
        start = raw.find("{")
        if start >= 0:
            raw = raw[start:]
    return json.loads(raw)


def _latest_task_graph_id() -> str:
    settings = get_settings()
    with sqlite3.connect(db_path_for(StateDatabase.WORK, settings.paths.db_path)) as conn:
        row = conn.execute(
            "SELECT task_graph_id FROM task_graphs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_verify_cli_runs_json_plan(test_env, monkeypatch) -> None:
    work = test_env["temp_dir"] / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    (work / "artifact.txt").write_text("done\n", encoding="utf-8")
    plan = work / "verification.json"
    plan.write_text(
        json.dumps(
            {
                "checks": [
                    {
                        "type": "file_exists",
                        "name": "artifact",
                        "path": "artifact.txt",
                        "kind": "file",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["verify", str(plan), "--json"])

    assert result.exit_code == 0
    payload = _json(result.stdout)
    assert payload["status"] == "pass"
    assert payload["checks"][0]["status"] == "pass"
    trace = AgentRunTraceStore(get_settings().paths.state_dir).get(payload["trace_id"])
    assert trace.verification_result is not None
    assert trace.verification_result.status == "pass"


def test_verify_cli_marks_task_without_checks_unverified(test_env) -> None:
    _ = test_env
    planned = runner.invoke(app, ["tasks", "plan", "Prepare a concise weekly brief", "--json"])
    assert planned.exit_code == 0
    planned_payload = _json(planned.stdout)
    plan_trace = AgentRunTraceStore(get_settings().paths.state_dir).get(planned_payload["trace_id"])
    assert plan_trace.task_run is not None
    assert plan_trace.task_run.task_id == planned_payload["task_graph_id"]
    task_graph_id = _latest_task_graph_id()

    result = runner.invoke(app, ["verify", task_graph_id, "--json"])

    assert result.exit_code == 1
    payload = _json(result.stdout)
    assert payload["status"] == "unverified"
    assert "No deterministic output artifact" in payload["reason"]
    trace = AgentRunTraceStore(get_settings().paths.state_dir).get(payload["trace_id"])
    assert trace.events[0].status == "unverified"


def test_checkpoint_diff_and_rewind_cli(test_env, monkeypatch) -> None:
    work = test_env["temp_dir"] / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    note = work / "note.txt"
    note.write_text("before\n", encoding="utf-8")

    created = runner.invoke(app, ["checkpoint", "note.txt", "--label", "before edit", "--json"])
    assert created.exit_code == 0
    created_payload = _json(created.stdout)
    checkpoint_id = created_payload["checkpoint_id"]
    trace = AgentRunTraceStore(get_settings().paths.state_dir).get(created_payload["trace_id"])
    assert trace.checkpoints[0].checkpoint_id == checkpoint_id

    note.write_text("after\n", encoding="utf-8")
    diffed = runner.invoke(app, ["checkpoints", "diff", checkpoint_id, "--json"])
    assert diffed.exit_code == 0
    diff_payload = _json(diffed.stdout)
    assert diff_payload["summary"]["modified"] == 1

    rewound = runner.invoke(app, ["rewind", checkpoint_id, "--yes", "--json"])
    assert rewound.exit_code == 0
    rewind_payload = _json(rewound.stdout)
    rewind_trace = AgentRunTraceStore(get_settings().paths.state_dir).get(
        rewind_payload["trace_id"]
    )
    assert rewind_trace.events[0].event_type == "agent.rewind"
    assert note.read_text(encoding="utf-8") == "before\n"


def test_traces_cli_lists_and_shows_agent_run_traces(test_env, monkeypatch) -> None:
    work = test_env["temp_dir"] / "trace-work"
    work.mkdir()
    monkeypatch.chdir(work)
    note = work / "note.txt"
    note.write_text("before\n", encoding="utf-8")

    created = runner.invoke(app, ["checkpoint", "note.txt", "--label", "trace seed", "--json"])
    assert created.exit_code == 0
    trace_id = _json(created.stdout)["trace_id"]

    listed = runner.invoke(app, ["traces", "agent-list", "--limit", "10", "--json"])
    assert listed.exit_code == 0
    list_payload = _json(listed.stdout)
    assert any(row["trace_id"] == trace_id for row in list_payload["traces"])

    shown = runner.invoke(app, ["traces", "agent-show", trace_id, "--json"])
    assert shown.exit_code == 0
    show_payload = _json(shown.stdout)
    assert show_payload["trace_id"] == trace_id
    assert show_payload["events"][0]["event_type"] == "agent.checkpoint"


def test_task_start_alias_creates_task_graph(test_env, monkeypatch) -> None:
    work = test_env["temp_dir"] / "work"
    work.mkdir()
    monkeypatch.chdir(work)

    result = runner.invoke(app, ["task", "start", "Prepare launch notes", "--json"])

    assert result.exit_code == 0
    payload = _json(result.stdout)
    assert payload["task_graph_id"].startswith("tg_")
    assert payload["verification_plan"]["status"] == "unverified_until_checks_added"
    trace = AgentRunTraceStore(get_settings().paths.state_dir).get(payload["trace_id"])
    assert trace.events[0].event_type == "tasks.start"


def test_skills_run_prepares_skill_package(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        [
            "skills",
            "run",
            "context-refinery",
            "Prepare a compact task brief",
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = _json(result.stdout)
    assert payload["status"] == "prepared"
    assert payload["skill"]["name"] == "context-refinery"
    assert "Prepare a compact task brief" in payload["prompt"]
