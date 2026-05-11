"""CLI tests for identity command routing."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.graph import PeopleGraphService
from brain.projects.store import ProjectStore
from brain.state import run_migrations
from brain.tasks.store import AgentTask, AgentTaskStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_identity_people_sync_tasks_reads_split_work_db(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    agent_store = AgentTaskStore(settings.paths.db_path)
    project_store = ProjectStore(settings.paths.db_path)
    agent_store.create(AgentTask(title="Prepare follow-up", owner="Alice Example"))
    project_store.create_task(title="Schedule review", owner="Alice Example")

    result = runner.invoke(app, ["identity", "people-sync", "--source", "tasks", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["source"] == "tasks"
    assert payload["tasks"]["agent_tasks"] == 1
    assert payload["tasks"]["scheduled_tasks"] == 1
    assert payload["tasks"]["linked"] >= 1


def test_identity_people_reconcile_backfills_reviewed_owner_links(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    from brain.graph import PeopleGraphService

    people = PeopleGraphService(settings.paths.db_path)
    alice = people.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:reconcile-owner",
    )

    agent_store = AgentTaskStore(settings.paths.db_path)
    project_store = ProjectStore(settings.paths.db_path)
    agent_task = agent_store.create(AgentTask(title="Prepare follow-up", owner="Alicia Example"))
    scheduled_task = project_store.create_task(title="Schedule review", owner="Alicia Example")

    unresolved = people.resolve_owner(
        "Alicia Example",
        source_kind="test",
        source_ref="seed:reconcile-owner",
    )
    assert unresolved.unresolved is True
    candidate = next(
        row
        for row in people.people_candidates(status="open")["candidates"]
        if row["owner_text"] == "Alicia Example"
    )
    approved = people.people_candidate_decide(
        candidate["candidate_id"],
        decision="approved",
        matched_person_id=alice["person_id"],
        decision_notes="manual review confirmed Alicia -> Alice",
        decided_by="tester",
    )
    assert approved["status"] == "approved"

    result = runner.invoke(app, ["identity", "people-reconcile", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["reconciled"] >= 2

    agent_row = agent_store.get(agent_task.task_id)
    scheduled_rows = project_store.list_tasks()
    scheduled_row = next(row for row in scheduled_rows if row["task_id"] == scheduled_task.task_id)
    assert agent_row is not None
    assert agent_row.owner_person_id == alice["person_id"]
    assert scheduled_row["owner_person_id"] == alice["person_id"]


def test_identity_people_candidate_decide_json_reports_applied_alias_hints(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    people = PeopleGraphService(settings.paths.db_path)
    alice = people.people_upsert(
        display_name="Alice Example",
        email="alice@example.com",
        source_kind="test",
        source_ref="seed:identity-alias-apply",
    )
    people.resolve_owner(
        "Alyce Example",
        source_kind="test",
        source_ref="seed:identity-alias-apply",
    )
    candidate = next(
        row
        for row in people.people_candidates(status="open")["candidates"]
        if row["owner_text"] == "Alyce Example"
    )
    candidate["metadata_json"]["llm_suggestion"] = {
        "decision": "match",
        "person_id": alice["person_id"],
        "confidence": 0.66,
        "rationale": "Manual backfill of llm suggestion for CLI flow.",
        "signals": ["nickname"],
        "identity_hints": {
            "alias_hints": ["Alyce Example"],
            "organization_hint": "Design",
            "role_hint": "Designer",
        },
    }
    people.person_repo.upsert_merge_candidate(
        people.person_repo.get_merge_candidate(candidate["candidate_id"]).model_copy(
            update={"metadata_json": candidate["metadata_json"]}
        )
    )

    result = runner.invoke(
        app,
        [
            "identity",
            "people-candidate-decide",
            candidate["candidate_id"],
            "--decision",
            "approved",
            "--matched-person-id",
            alice["person_id"],
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["status"] == "approved"
    assert payload["applied_identity_hints"]["applied_aliases"] == ["Alyce Example"]
    assert payload["applied_identity_hints"]["applied_organization"]["name"] == "Design"
    assert payload["applied_identity_hints"]["applied_role_hint"] == "Designer"


def test_identity_people_prune_json_removes_stale_legacy_people(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    people = PeopleGraphService(settings.paths.db_path)
    stale = people.people_upsert(
        display_name="Agent Focus",
        source_kind="legacy_graph_backfill",
        source_ref="seed:identity-prune",
        source_confidence=0.8,
    )
    people.people_upsert(
        display_name="Test User",
        source_kind="self_profile",
        source_ref="seed:self-profile",
        source_confidence=1.0,
    )

    preview = runner.invoke(app, ["identity", "people-prune", "--json"])
    assert preview.exit_code == 0
    preview_payload = json.loads(preview.stdout)
    assert preview_payload["candidate_count"] == 1
    assert preview_payload["rows"][0]["person_id"] == stale["person_id"]

    applied = runner.invoke(app, ["identity", "people-prune", "--apply", "--json"])
    assert applied.exit_code == 0
    applied_payload = json.loads(applied.stdout)
    assert applied_payload["deleted_people"] == 1
