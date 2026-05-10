"""Pydantic transport models for the local serve API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class CliRunRequest(BaseModel):
    argv: list[str] | None = None
    command: str | None = None
    cwd: str | None = None
    stream: bool = False
    timeout_s: int = Field(default=600, ge=1, le=3600)
    approval_request_id: str | None = None
    session_id: str = "serve"
    person_id: str = "local_ui"


class CliRunResponse(BaseModel):
    argv: list[str]
    cwd: str
    effect: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int


class ChatSendRequest(BaseModel):
    message: str
    session_id: str | None = None
    project_id: str | None = None
    provider: str = "openai"
    model: str | None = None
    web_mode: Literal["on", "off", "auto"] = "auto"
    top_k: int | None = None
    agent_profile: str | None = None
    conversation_mode: Literal["ask", "plan", "decide", "reflect", "execute", "brief"] | None = None
    apply_plan_id: str | None = None
    permission_mode: str | None = None
    approval_mode: str | None = None
    think_level: Literal["off", "low", "medium", "high"] | None = None
    antahkarana_enabled: bool | None = None
    skills_enabled: bool | None = None
    skills_debug: bool | None = None
    tool_sets: list[str] | None = None
    stream: bool = True


class ChatApprovalResumeRequest(BaseModel):
    stream: bool = True


class ChatSessionBranchRequest(BaseModel):
    from_event_id: int | None = Field(default=None, ge=1)
    resume_cursor: str | None = None
    target_session_id: str | None = None
    title: str | None = None


class ProjectPatchRequest(BaseModel):
    description: str | None = None
    status: str | None = None
    priority: str | None = None
    deadline: str | None = None
    instructions: str | None = None
    visibility: Literal["private", "shared", "organization"] | None = None
    knowledge_mode: Literal["curated", "retrieval"] | None = None


class ProjectKnowledgeCreateRequest(BaseModel):
    source_ref: str = Field(min_length=1)
    source_type: str = "file"
    title: str = ""
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProjectMemberCreateRequest(BaseModel):
    member_id: str = Field(min_length=1)
    display_name: str = ""
    role: Literal["can_use", "can_edit", "owner"] = "can_use"
    status: str = "active"


class ProjectSessionLinkRequest(BaseModel):
    session_id: str = Field(min_length=1)
    title: str = ""
    role: str = "chat"
    metadata: dict[str, Any] = Field(default_factory=dict)


class BackgroundSessionHealthPolicyModel(BaseModel):
    enabled: bool = True
    action: Literal["approval", "pause"] = "approval"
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


class BackgroundSessionStartRequestModel(BaseModel):
    goal: str = Field(min_length=1)
    session_id: str | None = None
    engine: Literal["native", "claude", "codex"] = "native"
    runner_kind: Literal["chat", "agentic", "bridge"] = "chat"
    title: str = ""
    cwd: str | None = None
    provider: str = "openai"
    model: str | None = None
    web_mode: Literal["on", "off", "auto"] = "auto"
    top_k: int = Field(default=8, ge=1, le=50)
    agent_profile: str | None = None
    tool_sets: list[str] | None = None
    permission_mode: str | None = None
    approval_mode: str | None = None
    think_level: Literal["off", "low", "medium", "high"] | None = None
    context_topic: str | None = None
    no_context: bool = False
    detach: bool = True
    max_retries: int = Field(default=0, ge=0, le=10)
    expires_at: str | None = None
    health_policy: BackgroundSessionHealthPolicyModel | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class BackgroundSessionResumeRequest(BaseModel):
    detach: bool = True
    from_event_id: int | None = Field(default=None, ge=1)
    resume_cursor: str | None = None
    target_session_id: str | None = None


class BackgroundSessionBranchRequest(BaseModel):
    from_checkpoint: int = Field(ge=1)
    goal: str = Field(min_length=1, max_length=32000)
    detach: bool = True


class BackgroundSessionRecoverRequest(BaseModel):
    action: Literal["resume", "expire", "cancel"]
    detach: bool = True


class BackgroundSessionAutomationCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1)
    schedule: str = Field(min_length=1, max_length=120)
    status: Literal["active", "paused"] = "active"
    engine: Literal["native", "claude", "codex"] = "native"
    runner_kind: Literal["chat", "agentic", "bridge"] = "chat"
    scout_kind: str = "scout"
    cwd: str | None = None
    provider: str | None = None
    model: str | None = None
    web_mode: Literal["on", "off", "auto"] = "auto"
    top_k: int = Field(default=8, ge=1, le=50)
    agent_profile: str | None = None
    permission_mode: str | None = None
    approval_mode: str | None = None
    think_level: Literal["off", "low", "medium", "high"] | None = None
    context_topic: str | None = None
    no_context: bool = False
    task_title: str | None = None
    task_description: str | None = None
    task_priority: Literal["low", "medium", "high", "critical"] = "medium"
    project_id: str | None = None
    workflow_id: str | None = None
    workflow_inputs: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    generate_invoke_token: bool = False


class BackgroundSessionAutomationRunRequest(BaseModel):
    due_only: bool = False
    dry_run: bool = False
    detach: bool = True
    as_of: datetime | None = None
    limit: int = Field(default=20, ge=1, le=200)
    message: str | None = Field(
        default=None,
        max_length=32000,
        description="Optional context merged into the background session goal.",
    )


class ImprovementSessionRunRequest(BaseModel):
    session_id: str
    provider: str | None = None
    attempts: int | None = Field(default=None, ge=1, le=50)
    metric_threshold: float = Field(default=90.0, ge=0.0, le=100.0)
    judge_threshold: float = Field(default=90.0, ge=0.0, le=100.0)
    synthetic_guards: list[str] | None = None
    synthetic_pack: str = "smoke"
    stream: bool = True


class PolicySimulationRequest(BaseModel):
    command: str = ""
    tool: str = ""
    tool_args: dict[str, Any] = Field(default_factory=dict)
    action_class: str = ""
    approval_mode: str = "safe"
    persist: bool = True


class ContextRankHintCleanupRequest(BaseModel):
    apply: bool = False


class QualityReplayCreateRequest(BaseModel):
    quality_run_id: str | None = None
    trace_id: str | None = None
    session_id: str | None = None
    notes: str = ""


class SearchRequest(BaseModel):
    query: str
    top_k: int = Field(default=10, ge=1, le=100)
    sources: list[Literal["docs", "chats", "decisions", "events"]] | None = None


class SearchResultItem(BaseModel):
    item_id: str
    source_type: str
    title: str
    snippet: str
    score: float
    metadata: dict[str, Any] = Field(default_factory=dict)
    why_matched: str | None = None
    promoted_state: str | None = None
    source_freshness: str | None = None
    actions_available: list[str] = Field(default_factory=list)


class KnowledgeConvertRequest(BaseModel):
    item_id: str
    target: Literal["memory", "wiki", "task", "decision"]
    title: str | None = None


class ApprovalDecisionRequest(BaseModel):
    scope: Literal["agent", "person", "global"] = "agent"
    persist_rule: bool = False


class MemoryForgetRequest(BaseModel):
    memory_id: str | None = None
    session_id: str | None = None
    memory_type: str | None = None
    key: str | None = None


class MemoryRedactRequest(BaseModel):
    memory_id: str
    replacement: str = "[REDACTED]"


class MemoryUpdateRequest(BaseModel):
    memory_id: str
    content: str | None = None
    category: str | None = None
    status: str | None = None
    importance: float | None = Field(default=None, ge=0.0, le=1.0)
    pinned: bool | None = None


class MemoryReviewDecisionRequest(BaseModel):
    reviewer: str = Field(default="operator", min_length=1, max_length=120)
    rationale: str | None = Field(default=None, max_length=4000)
    apply: bool = False


class AutomationDeleteRequest(BaseModel):
    delete_runs: bool = False


class IntegrationActionRequest(BaseModel):
    force: bool = False
    skip_sync: bool = False
    dry_run: bool = False
    limit: int = Field(default=20, ge=1, le=200)


class WorkflowAutomationCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1)
    schedule: str = Field(min_length=1, max_length=120)
    status: Literal["active", "paused"] = "active"
    task_priority: Literal["low", "medium", "high", "critical"] = "medium"
    project_id: str | None = None
    generate_invoke_token: bool = False


class WorkflowAutomationRunRequest(BaseModel):
    due_only: bool = False
    dry_run: bool = False
    as_of: datetime | None = None
    limit: int = Field(default=20, ge=1, le=200)
    message: str | None = Field(
        default=None,
        max_length=32000,
        description="Optional context appended to the materialized task (API/webhook triggers).",
    )


class WorkforceRunRequestModel(BaseModel):
    project_ids: list[str] = Field(default_factory=list)
    dry_run: bool = False
    detach: bool = True


class WorkforceAuthoringRequestModel(BaseModel):
    spec: dict[str, Any] = Field(default_factory=dict)


class N8nToolInvokeRequest(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)
    session_id: str = "serve:n8n"
    person_id: str = "n8n"
    approval_request_id: str | None = None


class SnapshotRequest(BaseModel):
    preset: Literal["default", "full", "light"] = "default"
    as_of: datetime | None = None
    include: list[str] | None = None
    schema_version: str = "v1"
