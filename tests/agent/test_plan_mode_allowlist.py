"""Plan-mode read allowlist coverage for agent toolsets."""

from __future__ import annotations

from brain.agent.plan_mode import PlanModeCallbacks


def test_plan_mode_allows_new_read_only_toolset_views() -> None:
    callbacks = PlanModeCallbacks()

    for name in (
        "checklist_read",
        "worker_check",
        "worker_list",
        "workspace_glob",
        "workspace_list",
        "workspace_read",
        "workspace_search",
    ):
        result = callbacks.on_pre_tool_use(name, {})
        assert result.allow is True
