from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.graph import ContextGraphStore
from brain.projects.store import ProjectStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_graph_enrich_links_decisions_commitments_and_actions(test_env):
    create_project = runner.invoke(app, ["projects", "create", "Alpha"])
    assert create_project.exit_code == 0, create_project.stdout

    settings = get_settings()
    project_store = ProjectStore(settings.paths.db_path)
    project = project_store.get_project(project_store.list_projects()[0]["project_id"])
    assert project is not None

    note = test_env["vault"] / "alpha_decision.md"
    note.write_text(
        """
# Alpha Decision

DECISION: Keep alpha rollout internal this month
rationale: support coverage is still thin
""".strip(),
        encoding="utf-8",
    )

    extracted = runner.invoke(
        app, ["decisions", "extract", str(note), "--project", "Alpha", "--json"]
    )
    assert extracted.exit_code == 0, extracted.stdout
    decision_id = json.loads(extracted.stdout)["files"][0]["decision_ids"][0]

    commitment = project_store.create_commitment(
        title="Finalize alpha checklist",
        project_id=project.project_id,
        owner="alice",
        due_date="2026-04-01",
        origin_type="decision",
        origin_ref=str(note),
    )
    reminded = runner.invoke(app, ["commitments", "remind", commitment.commitment_id, "--json"])
    assert reminded.exit_code == 0, reminded.stdout

    enriched = runner.invoke(app, ["graph", "enrich", "--json"])
    assert enriched.exit_code == 0, enriched.stdout
    payload = json.loads(enriched.stdout)
    assert payload["decisions"] >= 1
    assert payload["commitments"] >= 1
    assert payload["actions"] >= 1

    store = ContextGraphStore(settings.paths.db_path)
    decision_nodes = store.query_nodes("type:Decision", limit=20)
    commitment_nodes = store.query_nodes("type:Commitment", limit=20)
    action_nodes = store.query_nodes("type:Action", limit=20)

    assert any(row["name"] == "Keep alpha rollout internal this month" for row in decision_nodes)
    assert any(row["name"] == "Finalize alpha checklist" for row in commitment_nodes)
    assert any("Send reminder for commitment" in row["name"] for row in action_nodes)

    decision_node = next(
        row for row in decision_nodes if row["metadata_json"].find(decision_id) != -1
    )
    shown = store.get_node_with_neighbors(decision_node["node_id"])
    assert shown is not None
    neighbor_types = {row["neighbor_type"] for row in shown["neighbors"]}
    assert "Commitment" in neighbor_types or "Project" in neighbor_types
