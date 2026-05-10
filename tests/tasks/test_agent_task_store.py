"""Agent task store behavior tests."""

from __future__ import annotations

from brain.db.migrator import run_migrations
from brain.tasks.store import AgentTask, AgentTaskStore, TaskUpdate


def test_task_update_can_clear_nullable_fields(temp_dir) -> None:
    store = AgentTaskStore(temp_dir / "state")
    run_migrations(store.db_path)
    created = store.create(
        AgentTask(
            title="Follow up",
            due_at="2026-05-10T12:00:00+00:00",
            parent_id="parent_1",
            owner_person_id="person_1",
        )
    )

    updated = store.update(
        created.task_id,
        TaskUpdate(due_at=None, parent_id=None, owner_person_id=None),
    )
    reloaded = store.get(created.task_id)

    assert updated.due_at is None
    assert updated.parent_id is None
    assert updated.owner_person_id is None
    assert reloaded is not None
    assert reloaded.due_at is None
    assert reloaded.parent_id is None
    assert reloaded.owner_person_id is None
