"""Tests for SOTA workflow toolset additions (compose, execute, list, template, cron)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def registry_mock(tmp_path):
    mock = MagicMock()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    mock.settings.paths.state_dir = state_dir
    mock.settings.paths.project_root = tmp_path
    return mock


def _call(fn_name: str, registry, args: dict):
    import brain.agent.toolsets.workflow as mod

    fn = getattr(mod, fn_name)
    return fn(registry, args)


# ---------------------------------------------------------------------------
# compose_workflow
# ---------------------------------------------------------------------------


class TestComposeWorkflow:
    def test_basic(self, registry_mock):
        result = _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "build",
                "steps": [
                    {"id": "lint", "command": "echo lint"},
                    {"id": "test", "command": "echo test", "depends_on": ["lint"]},
                    {"id": "deploy", "command": "echo deploy", "depends_on": ["test"]},
                ],
            },
        )
        assert result["step_count"] == 3
        assert result["wave_count"] >= 1
        assert "workflow_id" in result

    def test_cycle_detection(self, registry_mock):
        result = _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "cycle",
                "steps": [
                    {"id": "a", "command": "echo a", "depends_on": ["b"]},
                    {"id": "b", "command": "echo b", "depends_on": ["a"]},
                ],
            },
        )
        assert "error" in result
        assert "Circular" in result["error"]

    def test_duplicate_ids(self, registry_mock):
        result = _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "dup",
                "steps": [
                    {"id": "a", "command": "echo 1"},
                    {"id": "a", "command": "echo 2"},
                ],
            },
        )
        assert "error" in result

    def test_missing_dependency(self, registry_mock):
        result = _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "bad_dep",
                "steps": [{"id": "a", "command": "echo a", "depends_on": ["nonexistent"]}],
            },
        )
        assert "error" in result

    def test_missing_name(self, registry_mock):
        result = _call(
            "_compose_workflow", registry_mock, {"name": "", "steps": [{"id": "a", "command": "x"}]}
        )
        assert "error" in result

    def test_parallel_waves(self, registry_mock):
        result = _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "parallel",
                "steps": [
                    {"id": "a", "command": "echo a"},
                    {"id": "b", "command": "echo b"},
                    {"id": "c", "command": "echo c", "depends_on": ["a", "b"]},
                ],
            },
        )
        # a and b should be in wave 0, c in wave 1
        assert result["wave_count"] == 2
        assert sorted(result["execution_order"][0]) == ["a", "b"]


# ---------------------------------------------------------------------------
# execute_workflow
# ---------------------------------------------------------------------------


class TestExecuteWorkflow:
    def _compose(self, registry_mock):
        return _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "simple",
                "steps": [
                    {"id": "s1", "command": "echo hello"},
                    {"id": "s2", "command": "echo world", "depends_on": ["s1"]},
                ],
            },
        )

    def test_execute(self, registry_mock):
        composed = self._compose(registry_mock)
        result = _call("_execute_workflow", registry_mock, {"workflow_id": composed["workflow_id"]})
        assert result["success"] is True
        assert result["steps"]["s1"]["status"] == "success"
        assert result["steps"]["s2"]["status"] == "success"

    def test_dry_run(self, registry_mock):
        composed = self._compose(registry_mock)
        result = _call(
            "_execute_workflow",
            registry_mock,
            {
                "workflow_id": composed["workflow_id"],
                "dry_run": True,
            },
        )
        assert result["dry_run"] is True
        assert "waves" in result

    def test_not_found(self, registry_mock):
        result = _call("_execute_workflow", registry_mock, {"workflow_id": "wf_nonexistent"})
        assert "error" in result

    def test_failed_step(self, registry_mock):
        composed = _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "fail",
                "steps": [
                    {"id": "bad", "command": "exit 1"},
                    {"id": "after", "command": "echo ok", "depends_on": ["bad"]},
                ],
            },
        )
        result = _call("_execute_workflow", registry_mock, {"workflow_id": composed["workflow_id"]})
        assert result["success"] is False
        assert result["steps"]["bad"]["status"] == "failed"
        assert result["steps"]["after"]["status"] == "skipped"


# ---------------------------------------------------------------------------
# list_workflows
# ---------------------------------------------------------------------------


class TestListWorkflows:
    def test_empty(self, registry_mock):
        result = _call("_list_workflows", registry_mock, {})
        assert result["count"] == 0

    def test_lists_composed(self, registry_mock):
        _call(
            "_compose_workflow",
            registry_mock,
            {
                "name": "wf1",
                "steps": [{"id": "a", "command": "echo 1"}],
            },
        )
        result = _call("_list_workflows", registry_mock, {})
        assert result["count"] == 1
        assert result["workflows"][0]["name"] == "wf1"


# ---------------------------------------------------------------------------
# cron_manage
# ---------------------------------------------------------------------------


class TestCronManage:
    def test_create_and_list(self, registry_mock):
        result = _call(
            "_cron_manage",
            registry_mock,
            {
                "action": "create",
                "schedule": "0 9 * * *",
                "command": "echo morning",
                "label": "morning",
            },
        )
        assert result["created"] is True
        cron_id = result["cron_id"]

        listing = _call("_cron_manage", registry_mock, {"action": "list"})
        assert listing["count"] == 1
        assert listing["crons"][0]["cron_id"] == cron_id

    def test_delete(self, registry_mock):
        created = _call(
            "_cron_manage",
            registry_mock,
            {
                "action": "create",
                "schedule": "* * * * *",
                "command": "echo x",
            },
        )
        result = _call(
            "_cron_manage", registry_mock, {"action": "delete", "cron_id": created["cron_id"]}
        )
        assert result["remaining"] == 0

    def test_delete_nonexistent(self, registry_mock):
        result = _call("_cron_manage", registry_mock, {"action": "delete", "cron_id": "cron_nope"})
        assert "error" in result

    def test_create_missing_fields(self, registry_mock):
        result = _call("_cron_manage", registry_mock, {"action": "create"})
        assert "error" in result

    def test_unknown_action(self, registry_mock):
        result = _call("_cron_manage", registry_mock, {"action": "frobnicate"})
        assert "error" in result
