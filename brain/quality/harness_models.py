"""Models and constants for operating-harness quality reports."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from .models import GateValue


HarnessSeverity = Literal["info", "warning", "error", "critical"]
HarnessNoiseTier = Literal["precise", "normal", "noisy"]
HarnessPipelineStage = Literal["scan", "process", "revalidate", "enrich", "export"]
HarnessPipelineStatus = Literal["pending", "running", "completed", "failed"]
HarnessRecordStatus = Literal["pending", "processed", "revalidated", "enriched", "error"]
HarnessVerdict = Literal["true-positive", "fixed", "false-positive", "uncertain"]
HarnessReviewRole = Literal[
    "reliability",
    "security-policy",
    "runtime-contract",
    "frontend-ux",
    "docs-help",
    "test-strategy",
]

REVIEW_ROLES: tuple[HarnessReviewRole, ...] = (
    "reliability",
    "security-policy",
    "runtime-contract",
    "frontend-ux",
    "docs-help",
    "test-strategy",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class HarnessFinding(BaseModel):
    """Structured finding emitted by the operating-harness audit layer."""

    id: str
    severity: HarnessSeverity = "warning"
    surface: str = "operating_harness"
    role: str = "runtime-contract"
    title: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)
    fix_hint: str = ""
    gate: GateValue = "HITL"
    metadata: dict[str, Any] = Field(default_factory=dict)


class HarnessCandidate(BaseModel):
    """Potential deterministic finding produced by a matcher before processing."""

    candidate_id: str
    matcher_id: str
    role: str
    surface: str
    noise_tier: HarnessNoiseTier = "normal"
    path: str
    line: int | None = None
    title: str
    severity: HarnessSeverity = "warning"
    evidence: dict[str, Any] = Field(default_factory=dict)
    fix_hint: str = ""
    gate: GateValue = "HITL"
    created_at: str = Field(default_factory=utc_now)

    def finding_key(self) -> str:
        normalized = " ".join(self.title.lower().split())
        return f"{self.matcher_id}:{normalized}:{self.path}"

    def to_finding(self) -> HarnessFinding:
        evidence = {
            **self.evidence,
            "path": self.path,
            "matcher_id": self.matcher_id,
            "candidate_id": self.candidate_id,
            "noise_tier": self.noise_tier,
        }
        if self.line is not None:
            evidence.setdefault("line", self.line)
        return HarnessFinding(
            id=self.candidate_id,
            severity=self.severity,
            surface=self.surface,
            role=self.role,
            title=self.title,
            evidence=evidence,
            fix_hint=self.fix_hint,
            gate=self.gate,
            metadata={"matcher_id": self.matcher_id, "finding_key": self.finding_key()},
        )


class HarnessAnalysisEntry(BaseModel):
    """Append-only pipeline history entry for one source file."""

    entry_id: str
    run_id: str
    stage: HarnessPipelineStage
    status: HarnessPipelineStatus
    matcher_id: str | None = None
    finding_id: str | None = None
    verdict: HarnessVerdict | None = None
    notes: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now)


class HarnessFileRecord(BaseModel):
    """Persisted quality-harness state for one source file."""

    path: str
    file_hash: str = ""
    status: HarnessRecordStatus = "pending"
    candidates: list[HarnessCandidate] = Field(default_factory=list)
    findings: list[HarnessFinding] = Field(default_factory=list)
    analysis_history: list[HarnessAnalysisEntry] = Field(default_factory=list)
    git_info: dict[str, Any] = Field(default_factory=dict)
    locked_by_run_id: str | None = None
    updated_at: str = Field(default_factory=utc_now)


class HarnessPipelineRun(BaseModel):
    """Summary for a persisted quality-harness pipeline stage run."""

    run_id: str
    stage: HarnessPipelineStage
    status: HarnessPipelineStatus
    started_at: str = Field(default_factory=utc_now)
    finished_at: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    stats: dict[str, Any] = Field(default_factory=dict)


class HarnessGcProposal(BaseModel):
    """Human-reviewable proposal from the harness GC loop."""

    proposal_id: str
    kind: Literal["skill", "agents", "lint", "replay_case", "docs", "campaign"] = "docs"
    priority: float = 0.0
    title: str
    rationale: str
    target: str = ""
    source_finding_ids: list[str] = Field(default_factory=list)
    suggested_action: str = ""
    requires_approval: bool = True


class HarnessAuditReport(BaseModel):
    """Offline audit report for agent-operating-harness readiness."""

    report_id: str
    generated_at: str = Field(default_factory=utc_now)
    repo_root: str
    role: str | None = None
    changed_only: bool = False
    changed_files: list[str] = Field(default_factory=list)
    findings: list[HarnessFinding] = Field(default_factory=list)
    coverage_gaps: list[dict[str, Any]] = Field(default_factory=list)
    stale_rules: list[dict[str, Any]] = Field(default_factory=list)
    docs_hygiene: list[dict[str, Any]] = Field(default_factory=list)
    oversized_agent_hostile_files: list[dict[str, Any]] = Field(default_factory=list)
    missing_remediation_hints: list[dict[str, Any]] = Field(default_factory=list)
    missing_replay_eval_coverage: list[dict[str, Any]] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


class HarnessGcReport(BaseModel):
    """Advisory report from the weekly harness cleanup loop."""

    report_id: str
    generated_at: str = Field(default_factory=utc_now)
    repo_root: str
    lookback: str
    proposals: list[HarnessGcProposal] = Field(default_factory=list)
    source_summary: dict[str, Any] = Field(default_factory=dict)
