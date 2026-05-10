"""Models for durable background agent sessions."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


BackgroundSessionEngine = Literal["native", "claude", "codex"]
BackgroundSessionRunnerKind = Literal["chat", "agentic", "bridge"]
BackgroundSessionStatus = Literal[
    "queued",
    "running",
    "awaiting_approval",
    "paused",
    "recovering",
    "completed",
    "failed",
    "cancelled",
]
HealthPolicyAction = Literal["approval", "pause"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_session_id() -> str:
    return f"bg_{uuid4().hex[:12]}"


def _default_artifact_id() -> str:
    return f"bga_{uuid4().hex[:12]}"


class BackgroundSessionHealthPolicy(BaseModel):
    """Operator policy for enforcing health/budget risk thresholds."""

    enabled: bool = True
    action: HealthPolicyAction = "approval"
    min_score: int | None = Field(default=35, ge=0, le=100)
    max_runtime_minutes: int | None = Field(default=120, ge=1, le=10080)
    max_total_tokens: int | None = Field(default=100_000, ge=1)
    max_cost_usd: float | None = Field(default=5.0, ge=0.0)
    max_context_usage_pct: float | None = Field(default=95.0, ge=0.0, le=100.0)
    max_failed_tool_calls: int | None = Field(default=3, ge=1)
    max_loop_warnings: int | None = Field(default=1, ge=1)
    max_repeated_plan_events: int | None = Field(default=3, ge=1)
    max_tool_latency_ms: int | None = Field(default=60_000, ge=1)
    max_events_without_evidence: int | None = Field(default=40, ge=1)
    escalate_on_warning: bool = False


class BackgroundSessionStartRequest(BaseModel):
    """Request envelope used by CLI and serve routes."""

    session_id: str = Field(default_factory=_default_session_id)
    engine: BackgroundSessionEngine = "native"
    runner_kind: BackgroundSessionRunnerKind = "chat"
    goal: str = Field(min_length=1)
    title: str = ""
    cwd: str | None = None
    provider: str = "openai"
    model: str | None = None
    web_mode: str = "auto"
    top_k: int = 8
    agent_profile: str | None = None
    tool_sets: list[str] | None = None
    permission_mode: str | None = None
    approval_mode: str | None = None
    think_level: str | None = None
    context_topic: str | None = None
    no_context: bool = False
    detach: bool = True
    max_retries: int = Field(default=0, ge=0, le=10)
    expires_at: str | None = None
    health_policy: BackgroundSessionHealthPolicy | None = None
    parent_session_id: str | None = None
    branch_source_event_id: int | None = None
    branch_resume_cursor: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class BackgroundSessionRecord(BaseModel):
    """Durable session metadata."""

    session_id: str
    engine: BackgroundSessionEngine
    runner_kind: BackgroundSessionRunnerKind = "chat"
    status: BackgroundSessionStatus = "queued"
    title: str = ""
    goal: str
    cwd: str | None = None
    provider: str = ""
    model: str = ""
    web_mode: str = "auto"
    top_k: int = 8
    agent_profile: str = ""
    permission_mode: str = ""
    approval_mode: str = ""
    think_level: str = ""
    task_graph_id: str | None = None
    workspace_id: str | None = None
    approval_request_id: str | None = None
    process_id: int | None = None
    attempt_count: int = 0
    max_retries: int = 0
    expires_at: str | None = None
    parent_session_id: str | None = None
    branch_source_event_id: int | None = None
    branch_resume_cursor: str | None = None
    last_heartbeat_at: str | None = None
    last_error: str = ""
    last_output: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)
    started_at: str | None = None
    ended_at: str | None = None


class BackgroundSessionCheckpoint(BaseModel):
    """Durable checkpoint row."""

    checkpoint_id: int | None = None
    session_id: str
    sequence: int
    checkpoint_type: str = "state"
    status: str = ""
    summary_text: str = ""
    context: dict[str, Any] = Field(default_factory=dict)
    engine_payload: dict[str, Any] = Field(default_factory=dict)
    resume_cursor: str | None = None
    created_at: str = Field(default_factory=_utc_now)


class BackgroundSessionArtifact(BaseModel):
    """Typed artifact produced or claimed by a background session."""

    artifact_id: str = Field(default_factory=_default_artifact_id)
    session_id: str
    artifact_type: str
    title: str = ""
    uri: str
    media_type: str = ""
    role: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_utc_now)
