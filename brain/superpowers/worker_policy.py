"""Policy surface for governed Claude/Codex worker routing."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


WorkerEngine = Literal["native", "claude", "codex"]
CodexApprovalMode = Literal["suggest", "auto-edit", "full-auto"]

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent / "worker_policy.yaml"


class SuperpowerWorkerRoutingPolicy(BaseModel):
    analysis_engine: WorkerEngine = "claude"
    review_engine: WorkerEngine = "claude"
    implementation_engine: WorkerEngine = "codex"
    fallback_engine: WorkerEngine = "native"


class SuperpowerWorkerContextPolicy(BaseModel):
    include_environment_snapshot: bool = True
    include_workspace_context: bool = True
    include_vault_context: bool = True
    max_context_chars: int = Field(default=12_000, ge=1, le=64_000)
    environment_snapshot_max_chars: int = Field(default=4_000, ge=500, le=16_000)


class SuperpowerWorkerSafetyPolicy(BaseModel):
    codex_default_approval_mode: CodexApprovalMode = "suggest"
    claude_default_permission_mode: str = "plan"
    require_background_approval_for_write: bool = True
    review_after_edit: bool = True
    allow_full_auto: bool = False


class SuperpowerWorkerTracePolicy(BaseModel):
    require_structured_output: bool = True
    persist_bridge_events: bool = True
    persist_environment_snapshot: bool = True


class SuperpowerWorkerPolicy(BaseModel):
    schema_version: str = "superpower_worker_policy.v1"
    routing: SuperpowerWorkerRoutingPolicy = Field(default_factory=SuperpowerWorkerRoutingPolicy)
    context: SuperpowerWorkerContextPolicy = Field(default_factory=SuperpowerWorkerContextPolicy)
    safety: SuperpowerWorkerSafetyPolicy = Field(default_factory=SuperpowerWorkerSafetyPolicy)
    trace: SuperpowerWorkerTracePolicy = Field(default_factory=SuperpowerWorkerTracePolicy)

    def route_task(self, task: str, *, purpose: str | None = None) -> WorkerEngine:
        """Return the preferred worker engine for a task."""
        signal = f"{purpose or ''} {task or ''}".lower()
        if any(token in signal for token in ("review", "audit", "inspect", "assess")):
            return self.routing.review_engine
        if any(
            token in signal
            for token in (
                "implement",
                "write",
                "add",
                "fix",
                "refactor",
                "generate",
                "build",
                "test",
                "modify",
                "update",
            )
        ):
            return self.routing.implementation_engine
        return self.routing.analysis_engine


def load_worker_policy(path: str | Path | None = None) -> SuperpowerWorkerPolicy:
    """Load the worker policy, falling back to defaults if missing."""
    policy_path = Path(path) if path is not None else DEFAULT_POLICY_PATH
    if not policy_path.exists():
        return SuperpowerWorkerPolicy()
    payload = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
    return SuperpowerWorkerPolicy.model_validate(payload)


def dump_worker_policy(policy: SuperpowerWorkerPolicy) -> str:
    """Render a policy as stable ASCII YAML."""
    return yaml.safe_dump(
        policy.model_dump(mode="json"),
        sort_keys=False,
        allow_unicode=False,
    )
