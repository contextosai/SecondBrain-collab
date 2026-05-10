from __future__ import annotations

import json

from brain.actions import GovernedActionStore
from brain.config import get_settings
from brain.graph.store import ContextGraphStore
from brain.projects.store import ProjectStore
from brain.state import run_migrations


def test_project_store_mutations_keep_work_graph_warm(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    store = ProjectStore(settings.paths.db_path)
    project = store.create_project("Gamma")
    store.create_task("Draft launch note", project_id=project.project_id)
    store.create_commitment("Ship gamma beta", project_id=project.project_id, owner="alice")

    graph = ContextGraphStore(settings.paths.db_path)
    project_nodes = graph.query_nodes("type:Project")
    task_nodes = graph.query_nodes("type:Task")
    commitment_nodes = graph.query_nodes("type:Commitment")

    assert any(row["name"] == "Gamma" for row in project_nodes)
    assert any(row["name"] == "Draft launch note" for row in task_nodes)
    assert any(row["name"] == "Ship gamma beta" for row in commitment_nodes)


def test_governed_action_store_mutations_keep_work_graph_warm(test_env):
    settings = get_settings()
    settings.shell_exec.cwd_root = test_env["temp_dir"]
    run_migrations(settings.paths.db_path)

    actions = GovernedActionStore(settings.paths.db_path)
    action = actions.create_action(
        action_type="commitment_reminder",
        title="Send reminder for owner update",
        target="alice",
        status="pending_approval",
        requires_approval=True,
        approval_status="pending",
    )
    actions.update_action(action.action_id, status="denied", approval_status="denied")

    graph = ContextGraphStore(settings.paths.db_path)
    action_nodes = graph.query_nodes("type:Action")
    match = next(row for row in action_nodes if row["name"] == "Send reminder for owner update")
    metadata = json.loads(match["metadata_json"])

    assert metadata["action_type"] == "commitment_reminder"
    assert metadata["approval_status"] == "denied"
