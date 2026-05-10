"""Shared task workspace models."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskWorkspaceSpec(BaseModel):
    """Desired workspace execution posture for one task graph."""

    task_graph_id: str
    goal: str = ""
    permission_mode: str = "ask"
    sandbox_mode: str = "workspace-write"
    base_ref: str = ""
    dry_run: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class TaskWorkspaceRecord(BaseModel):
    """Durable record for one prepared task workspace/worktree."""

    workspace_id: str
    task_graph_id: str
    goal: str = ""
    workspace_path: Path
    artifact_root: Path
    base_ref: str = ""
    branch: str | None = None
    dry_run: bool = False
    status: Literal["active", "released", "leaked", "missing"] = "active"
    permission_mode: str = "ask"
    sandbox_mode: str = "workspace-write"
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)
    released_at: str | None = None


class TaskWorkspaceCleanupResult(BaseModel):
    """Outcome from releasing a task workspace."""

    task_graph_id: str
    workspace_id: str | None = None
    status: Literal["released", "leaked", "missing", "not_found"] = "released"
    cleaned_path: str | None = None
    released_at: str = Field(default_factory=_utc_now)
    detail: str = ""
