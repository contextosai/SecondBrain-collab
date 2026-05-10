from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app
from brain.cli._factory import _ensure_initialized
from brain.config import get_settings
from brain.projects.store import ProjectStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_decisions_retrospective_links_commitments_and_actions(test_env):
    _ensure_initialized()
    settings = get_settings()
    project_store = ProjectStore(settings.paths.db_path)
    project = project_store.create_project("Alpha")

    note = test_env["vault"] / "alpha_retro.md"
    note.write_text(
        """
# Alpha Retrospective

DECISION: Delay external alpha launch
rationale: onboarding and support coverage are not ready
alternative: launch to a small customer cohort
""".strip(),
        encoding="utf-8",
    )

    extracted = runner.invoke(
        app,
        ["decisions", "extract", str(note), "--project", "Alpha", "--json"],
    )
    assert extracted.exit_code == 0, extracted.stdout
    decision_id = json.loads(extracted.stdout)["files"][0]["decision_ids"][0]

    commitment = project_store.create_commitment(
        title="Revisit launch readiness with support owner",
        project_id=project.project_id,
        owner="alice",
        due_date="2000-01-01",
        origin_type="decision",
        origin_ref=str(note),
    )
    queued = runner.invoke(app, ["commitments", "remind", commitment.commitment_id, "--json"])
    assert queued.exit_code == 0, queued.stdout
    action_id = json.loads(queued.stdout)["action_id"]

    denied = runner.invoke(app, ["actions", "deny", action_id, "--json"])
    assert denied.exit_code == 0, denied.stdout

    result = runner.invoke(app, ["decisions", "retrospective", decision_id, "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["decision"]["decision_id"] == decision_id
    assert payload["summary"]["assessment"] == "at_risk"
    assert payload["summary"]["stale_commitment_count"] == 1
    assert payload["summary"]["denied_action_count"] == 1
    assert payload["linked_commitments"][0]["commitment_id"] == commitment.commitment_id
    assert payload["linked_actions"][0]["action_id"] == action_id
    assert payload["recommendations"]


def test_decisions_retrospective_text_renders_sections(test_env):
    _ensure_initialized()
    note = test_env["vault"] / "latest_decision.md"
    note.write_text(
        """
DECISION: Keep the rollout internal
rationale: instrumentation is incomplete
""".strip(),
        encoding="utf-8",
    )

    extracted = runner.invoke(app, ["decisions", "extract", str(note), "--json"])
    assert extracted.exit_code == 0, extracted.stdout

    result = runner.invoke(app, ["decisions", "retrospective"])
    assert result.exit_code == 0, result.stdout
    assert "Outcome Signals" in result.stdout
    assert "Recommendations" in result.stdout
