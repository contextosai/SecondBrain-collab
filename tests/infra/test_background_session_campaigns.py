from __future__ import annotations

import pytest

from brain.background_sessions.campaigns import (
    BackgroundSessionCampaignDescriptor,
    CampaignRoleAssignment,
    build_campaign_descriptor,
)


def test_campaign_descriptor_defaults_write_roles_to_task_workspaces() -> None:
    descriptor = build_campaign_descriptor(
        goal="Ship a harness upgrade",
        roles=["planner", "implementer", "reviewer"],
        max_agents=5,
        token_budget=100_000,
        time_budget_minutes=120,
    )

    implementer = next(role for role in descriptor.roles if role.role == "implementer")
    assert implementer.write_capable is True
    assert implementer.workspace_policy == "task_workspace"
    assert "sb quality gate --surface all" in descriptor.merge_gates
    assert descriptor.token_budget == 100_000


def test_campaign_descriptor_rejects_role_counts_over_agent_budget() -> None:
    with pytest.raises(ValueError, match="role counts exceed max_agents"):
        BackgroundSessionCampaignDescriptor(
            goal="Too much parallelism",
            max_agents=1,
            roles=[
                CampaignRoleAssignment(role="planner", count=1),
                CampaignRoleAssignment(role="reviewer", count=1),
            ],
        )
