"""Data models for Claude Code Routine templates."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class TriggerType(str, Enum):
    SCHEDULE = "schedule"
    API = "api"
    GITHUB = "github"


class ScheduleConfig(BaseModel):
    cron: str = ""
    description: str = ""  # human-readable, e.g. "nightly at 2am"
    one_off: bool = False


class GitHubConfig(BaseModel):
    event: str = "pull_request"
    action: str = "opened"
    filter_description: str = ""


class RoutineTemplate(BaseModel):
    name: str
    description: str
    trigger_type: TriggerType
    schedule: ScheduleConfig | None = None
    github: GitHubConfig | None = None
    prompt: str
    model: str = "claude-haiku-4-5-20251001"
    mcp_servers: list[str] = Field(default_factory=lambda: ["secondbrain"])
    tags: list[str] = Field(default_factory=list)

    @property
    def slug(self) -> str:
        return self.name.lower().replace(" ", "-")

    def schedule_command(self) -> str:
        """Return the `/schedule` CLI invocation to create this routine."""
        if self.trigger_type == TriggerType.SCHEDULE and self.schedule:
            timing = self.schedule.description or self.schedule.cron
            return f"/schedule {timing}, {self.description}"
        if self.trigger_type == TriggerType.API:
            return (
                f"# Create via web: https://claude.ai/code/routines\n"
                f"# Name: {self.name}\n"
                f"# Trigger: API\n"
                f"# Prompt: (see template prompt below)"
            )
        if self.trigger_type == TriggerType.GITHUB and self.github:
            return (
                f"# Create via web: https://claude.ai/code/routines\n"
                f"# Name: {self.name}\n"
                f"# Trigger: GitHub {self.github.event}.{self.github.action}\n"
                f"# Prompt: (see template prompt below)"
            )
        return f"/schedule {self.description}"

    def to_summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "trigger_type": self.trigger_type.value,
            "model": self.model,
            "tags": self.tags,
            "schedule": self.schedule.model_dump() if self.schedule else None,
            "github": self.github.model_dump() if self.github else None,
        }
