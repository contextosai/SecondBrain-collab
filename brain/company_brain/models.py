"""Typed Company Brain compile outputs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from brain.contracts.envelopes import Citation, now_iso

CompanyBrainEntryKind = Literal["process", "policy", "decision", "open_loop"]
CompanyBrainDiffSubject = Literal["entry", "skill"]
CompanyBrainDiffOperation = Literal["added", "removed", "changed"]


class _CompanyBrainDataModel(BaseModel):
    """Base model for standalone Company Brain datastore records."""

    model_config = ConfigDict(populate_by_name=True)


CompanyKnowledgeAtomType = Literal["fact", "process", "policy", "decision", "open_loop"]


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


class CompanyBrainWorkspace(_CompanyBrainDataModel):
    """One isolated Company Brain workspace in the standalone datastore."""

    workspace_id: str
    name: str = ""
    root_path: str = ""
    description: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class CompanyBrainSourceDocument(_CompanyBrainDataModel):
    """One source artifact tracked by a Company Brain workspace."""

    document_id: str = Field(validation_alias=AliasChoices("document_id", "source_document_id"))
    workspace_id: str = ""
    source_path: str = ""
    source_uri: str = ""
    source_type: str = "local_file"
    title: str = ""
    content_hash: str = ""
    document_type: str = "markdown"
    version: str | None = None
    source_updated_at: str | None = None
    ingested_at: str = Field(default_factory=now_iso)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)

    @property
    def source_document_id(self) -> str:
        """Object-specific alias for ``document_id``."""
        return self.document_id


class CompanyBrainEvidenceReceipt(_CompanyBrainDataModel):
    """Auditable evidence span captured from a source document."""

    receipt_id: str = Field(
        validation_alias=AliasChoices("receipt_id", "evidence_receipt_id", "evidence_id")
    )
    workspace_id: str = ""
    document_id: str = Field(
        default="", validation_alias=AliasChoices("document_id", "source_document_id")
    )
    evidence_hash: str = ""
    source_uri: str = ""
    source_path: str = ""
    line_start: int | None = None
    line_end: int | None = None
    anchor: str | None = None
    excerpt: str = ""
    text_span: str | None = None
    chunk_hash: str = ""
    confidence: float = 1.0
    retrieved_at: str = Field(default_factory=now_iso)
    permissions: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)

    @property
    def evidence_receipt_id(self) -> str:
        """Object-specific alias for ``receipt_id``."""
        return self.receipt_id

    @property
    def evidence_id(self) -> str:
        """Short alias for ``receipt_id``."""
        return self.receipt_id

    @property
    def source_document_id(self) -> str:
        """Object-specific alias for ``document_id``."""
        return self.document_id


class CompanyBrainKnowledgeAtom(_CompanyBrainDataModel):
    """One normalized knowledge claim derived from Company Brain evidence."""

    atom_id: str = Field(validation_alias=AliasChoices("atom_id", "knowledge_atom_id"))
    workspace_id: str = ""
    run_id: str | None = None
    kind: str = "fact"
    atom_type: CompanyKnowledgeAtomType = "fact"
    title: str = ""
    statement: str = ""
    content: str = ""
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence_score: float = 1.0
    freshness_score: float = 1.0
    sensitivity_level: str = "internal"
    source_document_id: str | None = None
    receipt_ids: list[str] = Field(default_factory=list)
    evidence_receipt_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    valid_from: str | None = None
    valid_until: str | None = None
    supersedes: list[str] = Field(default_factory=list)
    superseded_by: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)

    @property
    def knowledge_atom_id(self) -> str:
        """Object-specific alias for ``atom_id``."""
        return self.atom_id


class CompanyBrainRun(_CompanyBrainDataModel):
    """One deterministic Company Brain compiler/indexing run."""

    run_id: str
    workspace_id: str = ""
    run_type: str = "compile"
    status: str = "pending"
    source_root: str = ""
    source_count: int = 0
    entry_counts: dict[str, int] = Field(default_factory=dict)
    skill_count: int = 0
    atom_count: int = 0
    input_hash: str = ""
    report_hash: str = ""
    summary: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    started_at: str | None = None
    completed_at: str | None = None
    finished_at: str | None = None
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class CompanyBrainDataStoreStatus(BaseModel):
    """Operator-facing status for the standalone Company Brain DB."""

    db_path: str
    initialized: bool
    schema_version: int = 0
    workspace_count: int = 0
    source_document_count: int = 0
    evidence_receipt_count: int = 0
    knowledge_atom_count: int = 0
    procedure_skill_count: int = 0
    procedure_skill_run_count: int = 0
    run_count: int = 0


class CompanyBrainProcedureSkill(_CompanyBrainDataModel):
    """One executable company procedure skill stored in the standalone DB."""

    skill_id: str
    workspace_id: str = ""
    run_id: str | None = None
    title: str = ""
    trigger: str = ""
    instructions: list[str] = Field(default_factory=list)
    source_entry_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    safety_notes: list[str] = Field(default_factory=list)
    evidence_receipt_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class CompanyBrainProcedureSkillRunStep(_CompanyBrainDataModel):
    """One planned step in a Company Brain procedure skill dry-run."""

    step_id: str
    title: str
    status: str = "planned"
    approval_required: bool = False
    evidence_receipt_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CompanyBrainProcedureSkillRun(_CompanyBrainDataModel):
    """One dry-run trace for a stored Company Brain procedure skill."""

    run_id: str
    skill_id: str
    workspace_id: str = ""
    mode: str = "dry_run"
    status: str = "dry_run_completed"
    step_count: int = 0
    approval_required: bool = False
    inputs: dict[str, Any] = Field(default_factory=dict)
    steps: list[CompanyBrainProcedureSkillRunStep] = Field(default_factory=list)
    evidence_receipt_ids: list[str] = Field(default_factory=list)
    policy_controls: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    completed_at: str | None = None


class CompanyBrainSearchHit(BaseModel):
    """One ranked Company Brain knowledge hit with source evidence."""

    atom: CompanyBrainKnowledgeAtom
    score: float = 0.0
    matched_terms: list[str] = Field(default_factory=list)
    source_document: CompanyBrainSourceDocument | None = None
    evidence_receipts: list[CompanyBrainEvidenceReceipt] = Field(default_factory=list)


class CompanyBrainSearchResult(BaseModel):
    """Deterministic search result over the standalone Company Brain DB."""

    query: str
    workspace_id: str | None = None
    kind: str | None = None
    limit: int = 10
    hit_count: int = 0
    hits: list[CompanyBrainSearchHit] = Field(default_factory=list)


class CompanyBrainEvidenceReview(BaseModel):
    """Antahkarana-informed review over Company Brain evidence hits."""

    approved: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence_count: int = 0
    source_count: int = 0
    concern_count: int = 0
    concerns: list[str] = Field(default_factory=list)
    contradictions: list[dict[str, str]] = Field(default_factory=list)
    decision_memo: str = ""


CompanyWorkspace = CompanyBrainWorkspace
CompanySourceDocument = CompanyBrainSourceDocument
CompanyEvidenceReceipt = CompanyBrainEvidenceReceipt
CompanyKnowledgeAtom = CompanyBrainKnowledgeAtom
