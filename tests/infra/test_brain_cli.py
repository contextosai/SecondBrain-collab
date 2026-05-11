"""CLI coverage for sb brain commands."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.intelligence import Insight, InsightStore
from brain.memory import content_hash
from brain.state import EventLog, run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_brain_insights_query_returns_relevant_matches(test_env):
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    store = InsightStore(settings.paths.db_path, event_log=event_log)

    store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="pattern",
            title="Deployment incident cluster",
            content="Rollback incidents often follow schema drift during deployment.",
            content_hash=content_hash(
                "Deployment incident cluster: Rollback incidents often follow schema drift during deployment."  # noqa: E501
            ),
            importance=0.6,
        )
    )
    store.add(
        Insight(
            insight_id="",
            status="active",
            insight_type="theme",
            title="Billing optimization",
            content="Cost reduction is tied to cache hit rates.",
            content_hash=content_hash(
                "Billing optimization: Cost reduction is tied to cache hit rates."
            ),
            importance=0.9,
        )
    )

    result = runner.invoke(app, ["brain", "insights", "--query", "deployment rollback", "--json"])
    assert result.exit_code == 0

    rows = json.loads(result.stdout)
    assert rows
    top_blob = f"{rows[0]['title']} {rows[0]['content']}".lower()
    assert "deployment" in top_blob or "rollback" in top_blob


def test_brain_research_queue_enqueue_and_list_json(test_env):
    _ = test_env

    enqueue = runner.invoke(
        app,
        [
            "brain",
            "research-queue",
            "enqueue",
            "migration backlog",
            "--query",
            "updated_at missing",
            "--json",
        ],
    )
    assert enqueue.exit_code == 0
    row = json.loads(enqueue.stdout)
    assert row["queue_id"]
    assert row["status"] in {"pending", "running"}

    listed = runner.invoke(app, ["brain", "research-queue", "list", "--json"])
    assert listed.exit_code == 0
    rows = json.loads(listed.stdout)
    assert any(item["queue_id"] == row["queue_id"] for item in rows)


def test_brain_chief_run_and_list_json(test_env):
    env = test_env
    (env["vault"] / "planning.md").write_text(
        "OPENLOOP: finalize runbook migration validation\n", encoding="utf-8"
    )

    enqueue = runner.invoke(
        app,
        [
            "brain",
            "research-queue",
            "enqueue",
            "chief backlog seed",
            "--query",
            "queue seed",
            "--json",
        ],
    )
    assert enqueue.exit_code == 0

    dry_run = runner.invoke(app, ["brain", "chief", "run", "--dry-run", "--json"])
    assert dry_run.exit_code == 0
    notes = json.loads(dry_run.stdout)
    assert notes

    run_live = runner.invoke(app, ["brain", "chief", "run", "--json"])
    assert run_live.exit_code == 0
    persisted = json.loads(run_live.stdout)
    assert persisted

    listed = runner.invoke(app, ["brain", "chief", "list", "--json"])
    assert listed.exit_code == 0
    listed_notes = json.loads(listed.stdout)
    assert listed_notes
