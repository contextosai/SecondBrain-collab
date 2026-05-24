"""Typed Company Brain compile outputs.

Storage models (LongTermMemory, SourceEvidenceUnit, DecisionRecord, workspace
config) live in their respective shared subsystems — see
:mod:`brain.memory.models`, :mod:`brain.decisions.catalog`, and
:mod:`brain.company_brain.workspace`. This module only owns the deterministic
*compile output* shape produced by :func:`brain.company_brain.compile_company_brain`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from brain.contracts.envelopes import Citation, now_iso

CompanyBrainEntryKind = Literal["process", "policy", "decision", "open_loop"]
CompanyBrainDiffSubject = Literal["entry", "skill"]
CompanyBrainDiffOperation = Literal["added", "removed", "changed"]


class CompanyBrainEntry(BaseModel):
    """One cited operating-knowledge entry in a Company Brain map."""

    entry_id: str
    kind: CompanyBrainEntryKind
    title: str
    summary: str
    body: str = ""
    owner: str | None = None
    source_path: str
    line: int
    anchor: str | None = None
    tags: list[str] = Field(default_factory=list)
    signals: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class CompanyBrainSkillDraft(BaseModel):
    """Agent-facing skill draft compiled from cited operating knowledge."""

    skill_id: str
    title: str
    trigger: str
    instructions: list[str] = Field(default_factory=list)
    source_entry_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    safety_notes: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class CompanyBrainSummary(BaseModel):
    """Compact compile summary."""

    source_root: str
    source_count: int = 0
    entry_counts: dict[str, int] = Field(default_factory=dict)
    skill_count: int = 0
    warnings: list[str] = Field(default_factory=list)


class CompanyBrainReport(BaseModel):
    """Deterministic report produced by the Company Brain compiler."""

    schema_version: Literal["secondbrain.company_brain.v1"] = "secondbrain.company_brain.v1"
    company: str = "company"
    generated_at: str = Field(default_factory=now_iso)
    summary: CompanyBrainSummary
    operating_map: list[CompanyBrainEntry] = Field(default_factory=list)
    skills: list[CompanyBrainSkillDraft] = Field(default_factory=list)


class CompanyBrainSkillFile(BaseModel):
    """One rendered SKILL.md artifact for a compiled Company Brain skill."""

    skill_name: str
    relative_path: str
    source_skill_id: str
    content: str


class CompanyBrainSkillWriteResult(BaseModel):
    """Result of writing compiled Company Brain skills to disk."""

    output_dir: str
    written: list[CompanyBrainSkillFile] = Field(default_factory=list)
    skipped: list[dict[str, str]] = Field(default_factory=list)


class CompanyBrainDiffChange(BaseModel):
    """One semantic Company Brain change between two compile reports."""

    subject: CompanyBrainDiffSubject
    operation: CompanyBrainDiffOperation
    item_id: str
    title: str
    fields: list[str] = Field(default_factory=list)
    before_hash: str | None = None
    after_hash: str | None = None
    before_source: str | None = None
    after_source: str | None = None


class CompanyBrainDiffSummary(BaseModel):
    """Compact Company Brain drift summary."""

    changed: bool = False
    total_changes: int = 0
    entry_added: int = 0
    entry_removed: int = 0
    entry_changed: int = 0
    skill_added: int = 0
    skill_removed: int = 0
    skill_changed: int = 0


class CompanyBrainDiffReport(BaseModel):
    """Semantic diff between two deterministic Company Brain reports."""

    schema_version: Literal["secondbrain.company_brain.diff.v1"] = (
        "secondbrain.company_brain.diff.v1"
    )
    baseline_company: str
    current_company: str
    baseline_generated_at: str
    current_generated_at: str
    summary: CompanyBrainDiffSummary
    changes: list[CompanyBrainDiffChange] = Field(default_factory=list)


class CompanyBrainBaselineInfo(BaseModel):
    """Metadata for one persisted Company Brain baseline."""

    name: str
    path: str
    company: str
    generated_at: str
    source_root: str
    source_count: int = 0
    entry_counts: dict[str, int] = Field(default_factory=dict)
    skill_count: int = 0
    report_hash: str
