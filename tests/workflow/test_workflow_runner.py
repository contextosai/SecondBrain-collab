"""Workflow runner integration tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from brain.config import get_settings
from brain.db.topology import StateDatabase, db_path_for
from brain.state import EventLog, run_migrations
from brain.workflows import WorkflowRunner
from brain.workflows.spec import parse_workflow_payload


class _StubTools:
    def run_with_context(self, name, arguments, *, run_context, confirm_write=False):  # noqa: ANN001
        _ = (name, arguments, run_context, confirm_write)
        raise RuntimeError("stub tool should not be called")


def test_workflow_run_persists_rows_and_artifact(tmp_path: Path, monkeypatch, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    runtime_db = db_path_for(StateDatabase.RUNTIME, settings.paths.db_path)
    work_db = db_path_for(StateDatabase.WORK, settings.paths.db_path)

    with sqlite3.connect(str(runtime_db)) as conn:
        conn.execute(
            """
            INSERT INTO events (event_id, ts, event_type, actor, status)
            VALUES ('evt_test_1', datetime('now'), 'unit.test', 'test', 'completed')
            """
        )
        conn.commit()

    monkeypatch.chdir(tmp_path)

    spec = parse_workflow_payload(
        {
            "id": "runner_test",
            "version": "1.0.0",
            "title": "Runner Test",
            "steps": [
                {
                    "id": "query",
                    "type": "run_query",
                    "template": {"sql": "SELECT event_type FROM events LIMIT 5"},
                },
                {
                    "id": "summary",
                    "type": "synthesize",
                    "template": "Rows found: {query.rowcount}",
                },
                {
                    "id": "artifact",
                    "type": "write_artifact",
                    "template": {
                        "path": "result.md",
                        "content_from_step": "summary",
                    },
                },
            ],
        }
    )

    runner = WorkflowRunner(
        settings=settings,
        event_log=EventLog(settings.paths.db_path),
        tools=_StubTools(),
        db_path=settings.paths.db_path,
    )

    summary = runner.run(workflow=spec, inputs={"query": "unused"}, session_id="sess_test")

    assert summary["status"] == "completed"
    assert summary["artifacts"]
    artifact_path = Path(summary["artifacts"][0])
    assert artifact_path.exists()
    assert "Rows found" in artifact_path.read_text(encoding="utf-8")

    with sqlite3.connect(str(work_db)) as conn:
        workflow_runs = conn.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0]
        workflow_events = conn.execute("SELECT COUNT(*) FROM workflow_run_events").fetchone()[0]
    assert workflow_runs >= 1
    assert workflow_events >= 1
