"""Shared models for artifact-oriented evaluation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ArtifactRef(BaseModel):
    path: str
    label: str = ""
    media_type: str = "application/octet-stream"
    exists: bool = False
    size_bytes: int = 0
    sha256: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class JudgeSpec(BaseModel):
    name: str
    judge_type: str = "deterministic"
    config: dict[str, Any] = Field(default_factory=dict)


class JudgeOutcome(BaseModel):
    judge: str
    status: str
    score: float = 0.0
    explanation: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class ArtifactEvaluationCase(BaseModel):
    case_id: str
    artifact: ArtifactRef
    outcomes: list[JudgeOutcome] = Field(default_factory=list)
    status: str = "pending"
    reason: str = ""


class ArtifactEvalRunSummary(BaseModel):
    eval_run_id: str
    suite: str
    status: str
    total: int
    passed: int
    failed: int
    cases: list[ArtifactEvaluationCase] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now)
