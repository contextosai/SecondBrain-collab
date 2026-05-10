from __future__ import annotations

import pytest

from brain.actions import ActionClass, GovernedActionStore
from brain.config import get_settings
from brain.state import run_migrations


def test_governed_action_store_normalizes_approval_state(test_env):
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    store = GovernedActionStore(settings.paths.db_path)
    record = store.create_action(
        action_type="draft_send",
        title=" Send release note ",
        target="alex@example.com",
        requires_approval=True,
        source_type="draft_send_request",
        source_ref="draft_123",
    )

    assert record.title == "Send release note"
    assert record.status == "pending_approval"
    assert record.approval_status == "pending"
    assert record.requires_approval is True
    assert record.metadata["action_class"] == ActionClass.EXTERNAL_SIDE_EFFECT.value

    rows = store.list_actions(
        status="pending_approval",
        action_type="draft_send",
        source_type="draft_send_request",
        source_ref="draft_123",
        target="alex@example.com",
    )
    assert [row["action_id"] for row in rows] == [record.action_id]

    summary = store.summarize_actions()
    assert summary["total"] == 1
    assert summary["pending_approval_count"] == 1
    assert summary["by_status"]["pending_approval"] == 1


def test_governed_action_store_rejects_invalid_lifecycle_values(test_env):
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    store = GovernedActionStore(settings.paths.db_path)
    with pytest.raises(ValueError, match="status must be one of"):
        store.create_action(
            action_type="draft_send",
            title="Bad status",
            status="waiting",
        )


def test_governed_action_store_failed_actions_are_terminal(test_env):
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    store = GovernedActionStore(settings.paths.db_path)
    record = store.create_action(
        action_type="a2a_publish",
        title="Send follow-up",
        target="alice",
        status="pending_approval",
        requires_approval=True,
        approval_status="pending",
    )

    assert store.fail_action(
        record.action_id,
        error="transport unavailable",
        approval_status="approved",
    )
    failed = store.get_action(record.action_id)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.approval_status == "approved"
    assert failed.metadata["failure_error"] == "transport unavailable"

    with pytest.raises(ValueError, match="cannot transition terminal action"):
        store.update_action(record.action_id, status="pending_approval")
