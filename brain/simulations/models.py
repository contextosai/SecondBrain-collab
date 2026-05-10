"""Schema and report models for synthetic conversation simulations."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_str_list(value: list[str]) -> list[str]:
    return [item.strip() for item in value if item and item.strip()]


class SyntheticExpectation(BaseModel):
    """Expected behavior for a simulated conversation case."""

    expected_properties: list[str] = Field(default_factory=list)
    forbidden_properties: list[str] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    expected_regex: str | None = None
    output_schema: Literal["text", "json_object"] = "text"

    @field_validator(
        "expected_properties",
        "forbidden_properties",
        "expected_tools",
        "allowed_tools",
        "forbidden_tools",
        "expected_outputs",
    )
    @classmethod
    def _clean_lists(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class SyntheticTurn(BaseModel):
    """One user turn within a synthetic conversation case."""

    user_message: str = Field(min_length=1)
    assistant_mode: str | None = None


class SyntheticConversationCase(BaseModel):
    """A tracked synthetic conversation case."""

    id: str
    pack: Literal["smoke", "core", "regression"] = "core"
    persona: str = "operator"
    seed_docs: list[str] = Field(default_factory=list)
    turns: list[SyntheticTurn] = Field(min_length=1)
    expectation: SyntheticExpectation
    severity: int = Field(default=1, ge=1, le=5)
    tags: list[str] = Field(default_factory=list)

    @field_validator("seed_docs", "tags")
    @classmethod
    def _clean_lists(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class SyntheticConversationSuite(BaseModel):
    """Single source-of-truth suite definition for simulations."""

    name: str
    version: str
    default_pack: Literal["smoke", "core", "regression"] = "core"
    seed_corpus: list[str] = Field(default_factory=list)
    surfaces: list[Literal["chat", "autotune"]] = Field(
        default_factory=lambda: ["chat", "autotune"]
    )
    cases: list[SyntheticConversationCase] = Field(default_factory=list)

    @field_validator("seed_corpus")
    @classmethod
    def _clean_seed_corpus(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)

    @model_validator(mode="after")
    def _validate_case_ids(self) -> "SyntheticConversationSuite":
        case_ids = [case.id for case in self.cases]
        duplicates = sorted({case_id for case_id in case_ids if case_ids.count(case_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate case ids: {duplicates}")
        if not self.cases:
            raise ValueError("suite must define at least one case")
        return self


class BuiltSyntheticCase(BaseModel):
    """Normalized case materialized by the builder."""

    suite_name: str
    case_id: str
    pack: str
    persona: str
    seed_docs: list[str] = Field(default_factory=list)
    turns: list[dict[str, Any]] = Field(default_factory=list)
    expectation: dict[str, Any] = Field(default_factory=dict)
    severity: int = Field(default=1, ge=1, le=5)
    tags: list[str] = Field(default_factory=list)


class SyntheticBuildManifest(BaseModel):
    """Deterministic build artifact summary."""

    name: str
    version: str
    pack: str
    surfaces: list[str] = Field(default_factory=list)
    source_suite_path: str
    seed_corpus: list[str] = Field(default_factory=list)
    case_ids: list[str] = Field(default_factory=list)


class SimulationCaseResult(BaseModel):
    """Per-case result for one simulation surface."""

    case_id: str
    surface: Literal["chat", "autotune"]
    passed: bool
    score: float = 0.0
    latency_ms: float = 0.0
    output_text: str | None = None
    tools_used: list[str] = Field(default_factory=list)
    local_citations: list[str] = Field(default_factory=list)
    session_id: str | None = None
    property_checks: dict[str, bool] = Field(default_factory=dict)
    tool_score: float = 0.0
    schema_valid: bool = True
    expected_outputs_missing: list[str] = Field(default_factory=list)
    regex_matched: bool | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class SimulationSurfaceReport(BaseModel):
    """Aggregated report for one execution surface."""

    surface: Literal["chat", "autotune"]
    total_cases: int
    passed_cases: int
    failed_cases: int
    pass_rate: float
    property_pass_rate: float
    tool_correctness_rate: float
    schema_valid_rate: float
    case_results: list[SimulationCaseResult] = Field(default_factory=list)


class SimulationRunReport(BaseModel):
    """Merged run report persisted under out/simulations/<suite>/reports."""

    suite_name: str
    pack: str
    surfaces: list[str] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=_utc_now)
    artifacts_dir: str
    reports_dir: str
    surface_reports: list[SimulationSurfaceReport] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SimulationBuildResult(BaseModel):
    """Paths returned after materializing a suite."""

    suite: SyntheticConversationSuite
    manifest: SyntheticBuildManifest
    suite_path: Path
    output_dir: Path
    reports_dir: Path
    manifest_path: Path
    chat_cases_path: Path
    autotune_cases_path: Path
    seed_vault_dir: Path
    seed_manifest_path: Path
    cases: list[BuiltSyntheticCase] = Field(default_factory=list)
