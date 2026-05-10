"""Typed descriptors for multi-agent background-session campaigns."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator


CampaignWorkspacePolicy = Literal["task_workspace", "read_only", "none"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_campaign_id() -> str:
    return f"campaign_{uuid4().hex[:12]}"


class CampaignRoleAssignment(BaseModel):
    """One role lane in a multi-agent campaign."""

    role: str
    count: int = Field(default=1, ge=1, le=100)
    engine: Literal["native", "claude", "codex"] = "native"
    runner_kind: Literal["chat", "agentic", "bridge"] = "chat"
    permission_mode: str = "ask"
    approval_mode: str = ""
    write_capable: bool = False
    workspace_policy: CampaignWorkspacePolicy = "read_only"
    ownership_scope: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _default_isolation(self) -> "CampaignRoleAssignment":
        if self.write_capable and self.workspace_policy != "task_workspace":
            self.workspace_policy = "task_workspace"
        if not self.ownership_scope:
            self.ownership_scope = [f"role:{self.role}"]
        return self


class BackgroundSessionCampaignDescriptor(BaseModel):
    """Advisory execution contract for a coordinated multi-agent campaign."""

    campaign_id: str = Field(default_factory=_default_campaign_id)
    goal: str = Field(min_length=1)
    roles: list[CampaignRoleAssignment] = Field(default_factory=list)
    max_agents: int = Field(default=5, ge=1, le=5000)
    token_budget: int | None = Field(default=None, ge=1)
    time_budget_minutes: int | None = Field(default=None, ge=1)
    success_metrics: list[str] = Field(default_factory=list)
    merge_gates: list[str] = Field(
        default_factory=lambda: [
            "sb quality harness review --role runtime-contract --changed-only",
            "sb quality gate --surface all",
        ]
    )
    review_roles: list[str] = Field(
        default_factory=lambda: [
            "reliability",
            "security-policy",
            "runtime-contract",
            "test-strategy",
        ]
    )
    task_workspace_isolation: bool = True
    created_at: str = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _fit_roles_to_budget(self) -> "BackgroundSessionCampaignDescriptor":
        total = sum(role.count for role in self.roles)
        if total > self.max_agents:
            raise ValueError("campaign role counts exceed max_agents")
        if self.task_workspace_isolation:
            for role in self.roles:
                if role.write_capable:
                    role.workspace_policy = "task_workspace"
        return self


def build_campaign_descriptor(
    *,
    goal: str,
    roles: list[str],
    max_agents: int = 5,
    token_budget: int | None = None,
    time_budget_minutes: int | None = None,
) -> BackgroundSessionCampaignDescriptor:
    """Create a conservative descriptor for future campaign launch surfaces."""

    assignments = [
        CampaignRoleAssignment(
            role=role,
            count=1,
            runner_kind="agentic" if role in {"implementer", "executor"} else "chat",
            write_capable=role in {"implementer", "executor"},
        )
        for role in roles[:max_agents]
    ]
    return BackgroundSessionCampaignDescriptor(
        goal=goal,
        roles=assignments,
        max_agents=max_agents,
        token_budget=token_budget,
        time_budget_minutes=time_budget_minutes,
        success_metrics=[
            "all assigned roles complete or explicitly hand off",
            "write-capable roles run in task workspaces",
            "merge gates pass before operator promotion",
        ],
    )
