from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.actions import GovernedActionStore
from brain.cli import app
from brain.config import get_settings

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_social_x_draft_review_loop(test_env) -> None:
    _ = test_env

    created = runner.invoke(
        app,
        [
            "social",
            "x",
            "drafts",
            "create",
            "--text",
            "Agent Engineering Note #1\n\nA tool call is not an action.",
            "--pillar",
            "Agent Engineering",
            "--format",
            "agent_engineering_note",
            "--source-ref",
            "repo://docs/how-to/workforces.md",
            "--audience",
            "AI builders",
            "--quality-score",
            "91",
            "--json",
        ],
    )
    assert created.exit_code == 0, created.stdout
    draft = json.loads(created.stdout)["draft"]
    assert draft["platform"] == "x"
    assert draft["status"] == "proposed"
    assert draft["post_format"] == "agent_engineering_note"

    listed = runner.invoke(app, ["social", "x", "drafts", "list", "--json"])
    assert listed.exit_code == 0, listed.stdout
    assert [row["draft_id"] for row in json.loads(listed.stdout)["drafts"]] == [draft["draft_id"]]

    shown = runner.invoke(app, ["social", "x", "drafts", "show", draft["draft_id"], "--json"])
    assert shown.exit_code == 0, shown.stdout
    assert json.loads(shown.stdout)["draft"]["source_refs"] == ["repo://docs/how-to/workforces.md"]

    reviewed = runner.invoke(
        app,
        [
            "social",
            "x",
            "drafts",
            "review",
            draft["draft_id"],
            "--decision",
            "approve",
            "--reviewer",
            "operator",
            "--notes",
            "Ready for governed publish queue.",
            "--json",
        ],
    )
    assert reviewed.exit_code == 0, reviewed.stdout
    reviewed_payload = json.loads(reviewed.stdout)["draft"]
    assert reviewed_payload["status"] == "approved"
    assert reviewed_payload["review_notes"] == "Ready for governed publish queue."

    queued = runner.invoke(
        app,
        ["social", "x", "drafts", "queue-publish", draft["draft_id"], "--json"],
    )
    assert queued.exit_code == 0, queued.stdout
    queued_payload = json.loads(queued.stdout)
    assert queued_payload["draft_id"] == draft["draft_id"]
    assert queued_payload["status"] == "pending_approval"
    assert queued_payload["approval_status"] == "pending"

    action = GovernedActionStore(get_settings().paths.db_path).get_action(
        queued_payload["action_id"]
    )
    assert action is not None
    assert action.action_type == "x_publish_post"
    assert action.status == "pending_approval"
    assert action.approval_status == "pending"
    assert action.metadata["social_draft_id"] == draft["draft_id"]
    assert action.metadata["text"].startswith("Agent Engineering Note #1")
    assert action.metadata["action_class"] == "external_side_effect"

    duplicate = runner.invoke(app, ["social", "x", "drafts", "queue-publish", draft["draft_id"]])
    assert duplicate.exit_code == 1
    assert "already has an open publish action" in duplicate.stdout

    history = runner.invoke(app, ["social", "x", "drafts", "history", draft["draft_id"], "--json"])
    assert history.exit_code == 0, history.stdout
    history_payload = json.loads(history.stdout)
    assert [row["action_id"] for row in history_payload["actions"]] == [queued_payload["action_id"]]

    proposed = runner.invoke(app, ["social", "x", "drafts", "list", "--json"])
    assert proposed.exit_code == 0, proposed.stdout
    assert json.loads(proposed.stdout)["drafts"] == []


def test_social_x_publish_queue_requires_approved_draft(test_env) -> None:
    _ = test_env

    created = runner.invoke(
        app,
        [
            "social",
            "x",
            "drafts",
            "create",
            "--text",
            "This is not approved yet.",
            "--pillar",
            "Agent Engineering",
            "--json",
        ],
    )
    assert created.exit_code == 0, created.stdout
    draft_id = json.loads(created.stdout)["draft"]["draft_id"]

    queued = runner.invoke(app, ["social", "x", "drafts", "queue-publish", draft_id])

    assert queued.exit_code == 1
    assert "must be approved before publish queueing" in queued.stdout
