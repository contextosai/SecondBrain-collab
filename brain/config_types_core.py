"""Core typed settings models for SecondBrain configuration."""

from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field


def _get_state_dir() -> Path:
    from brain.config import get_state_dir

    return get_state_dir()


def _get_vault_dir() -> Path:
    from brain.config import get_vault_dir

    return get_vault_dir()


def _get_prompts_dir() -> Path:
    from brain.config import get_prompts_dir

    return get_prompts_dir()


def _get_wiki_dir() -> Path:
    from brain.config import get_wiki_dir

    return get_wiki_dir()


class PathSettings(BaseModel):
    """Path configuration."""

    vault: Path = Field(default_factory=_get_vault_dir)
    prompts_dir: Path = Field(default_factory=_get_prompts_dir)
    state_dir: Path = Field(default_factory=_get_state_dir)
    wiki_dir: Path = Field(default_factory=_get_wiki_dir)

    @property
    def db_path(self) -> Path:
        return self.runtime_db_path

    @property
    def runtime_db_path(self) -> Path:
        return self.state_dir / "runtime.db"

    @property
    def memory_db_path(self) -> Path:
        return self.state_dir / "memory.db"

    @property
    def knowledge_db_path(self) -> Path:
        return self.state_dir / "knowledge.db"

    @property
    def work_db_path(self) -> Path:
        return self.state_dir / "work.db"

    @property
    def travel_db_path(self) -> Path:
        return self.state_dir / "travel.db"

    @property
    def legacy_events_db_path(self) -> Path:
        return self.state_dir / "events.db"

    @property
    def antahkarana_db_path(self) -> Path:
        return self.state_dir / "antahkarana.db"

    @property
    def codebase_db_path(self) -> Path:
        return self.state_dir / "codebase.db"

    @property
    def company_brain_db_path(self) -> Path:
        return self.state_dir / "company_brain.db"

    @property
    def chroma_dir(self) -> Path:
        return self.state_dir / "chroma"

    @property
    def retrieval_dir(self) -> Path:
        """Directory for the configured vector backend (lance/sqlite-vec/qdrant local)."""
        return self.state_dir / "retrieval"

    @property
    def migrations_dir(self) -> Path:
        from brain.db.topology import StateDatabase, domain_migrations_dir

        return domain_migrations_dir(StateDatabase.RUNTIME).parent

    @property
    def runs_dir(self) -> Path:
        """Directory where AgenticRunRecord JSON files are persisted for replay."""
        return self.state_dir / "runs"


class ChunkSettings(BaseModel):
    """Chunking configuration."""

    max_chunk_size: int = Field(default=1100, ge=100, le=10000)
    overlap: int = Field(default=180, ge=0, le=800)


class RetrievalSettings(BaseModel):
    """Retrieval configuration."""

    top_k: int = Field(default=5, ge=1, le=50)
    vector_weight: float = Field(default=0.7, ge=0.0, le=1.0)
    embedding_model: str = Field(
        default="BAAI/bge-m3",
        description=(
            "Default local embedding model. BGE-M3 is multilingual, supports dense+sparse "
            "and produces 1024-dim vectors. Override via SB_EMBED_PROVIDER + SB_EMBED_MODEL."
        ),
    )
    embedding_fallback_models: list[str] = Field(
        default=[
            "BAAI/bge-small-en-v1.5",
            "all-MiniLM-L6-v2",
            "intfloat/e5-small-v2",
        ]
    )
    embedding_provider: str = Field(
        default="auto",
        description=(
            "Embedding provider selector. 'auto' picks the first that initialises "
            "(env-driven), or set explicitly: voyage|openai|cohere|jina|st|bge-m3|ollama|hash."
        ),
    )
    reranker_enabled: bool = Field(
        default=True,
        description="Enable reranking after hybrid fusion",
    )
    reranker_kind: str = Field(
        default="cross-encoder",
        description="Reranker backend: cross-encoder|cohere|voyage",
    )
    reranker_model: str = Field(
        default="cross-encoder/ms-marco-MiniLM-L-6-v2",
        description="Reranker model name (semantics depend on reranker_kind)",
    )
    reranker_device: str | None = Field(
        default=None,
        description="Device for cross-encoder inference (None = auto)",
    )
    reranker_top_k_multiplier: int = Field(
        default=4,
        ge=2,
        le=20,
        description="Candidate pool multiplier before reranking (top_k * this = candidates)",
    )
    query_expansion_enabled: bool = Field(
        default=True,
        description="Generate paraphrase variants and RRF-fuse the dense results.",
    )
    query_expansion_max_variants: int = Field(
        default=3,
        ge=1,
        le=8,
        description="Number of paraphrase variants per query (LLM-driven).",
    )
    adaptive_top_k: bool = Field(
        default=True,
        description=(
            "Scale top_k to query intent: short factual ≤5, multi-hop synthesis up to 20."
        ),
    )
    vector_backend: str = Field(
        default="lancedb",
        description=(
            "Vector storage backend. Options: lancedb (default) | chroma | sqlite_vec | "
            "qdrant | memory. Override via SB_VECTOR_BACKEND env."
        ),
    )
    vector_uri: str | None = Field(
        default=None,
        description=(
            "Backend-specific URI/path. None → use the default state_dir/retrieval. "
            "For Qdrant server mode set SB_QDRANT_URL instead."
        ),
    )


class MemoryRetrievalSettings(BaseModel):
    """Memory retrieval configuration."""

    topk_semantic: int = Field(default=30, ge=1, le=200)
    topk_fts: int = Field(default=30, ge=1, le=200)


class MemoryDedupSettings(BaseModel):
    """Memory deduplication configuration."""

    sim_threshold: float = Field(default=0.92, ge=0.0, le=1.0)


class MemoryDecaySettings(BaseModel):
    """Memory decay configuration."""

    older_than_days: int = Field(default=90, ge=1, le=3650)


class MemorySettings(BaseModel):
    """Memory subsystem configuration."""

    enabled: bool = Field(default=True)
    llm_extraction: bool = Field(default=False)
    include_pending_in_context: bool = Field(default=False)
    auto_promote_categories: list[str] = Field(default_factory=list)
    token_budget: int = Field(default=800, ge=100, le=10000)
    retrieval: MemoryRetrievalSettings = Field(default_factory=MemoryRetrievalSettings)
    dedup: MemoryDedupSettings = Field(default_factory=MemoryDedupSettings)
    decay: MemoryDecaySettings = Field(default_factory=MemoryDecaySettings)
    ltm_budget: int = Field(default=10000, ge=100, le=500000)


class IngestSettings(BaseModel):
    """Ingest configuration."""

    supported_extensions: list[str] = Field(
        default=[
            ".md",
            ".markdown",
            ".txt",
            ".pdf",
            ".docx",
            ".doc",
            ".pptx",
            ".ppt",
            ".html",
            ".htm",
            ".epub",
            ".csv",
            ".xlsx",
            ".xls",
        ]
    )
    skip_hidden: bool = Field(default=True)
    incremental: bool = Field(default=True)
    max_artifact_bytes: int = Field(default=2_000_000, ge=1024, le=50_000_000)
    enable_dedupe: bool = Field(default=True)
    enable_transcript_mode: bool = Field(default=True)


class ScoringSettings(BaseModel):
    """Context-refinery scoring configuration."""

    utility_threshold_search: float = Field(default=0.28, ge=0.0, le=1.0)
    utility_threshold_promote: float = Field(default=0.58, ge=0.0, le=1.0)
    noise_threshold_quarantine: float = Field(default=0.72, ge=0.0, le=1.0)
    version: str = Field(default="context_refinery.v1")
    llm_rerank_enabled: bool = Field(default=False)
    llm_rerank_provider: str | None = Field(default=None)
    llm_rerank_model: str | None = Field(default=None)
    llm_rerank_max_candidates: int = Field(default=8, ge=1, le=50)
    llm_rerank_utility_margin: float = Field(default=0.12, ge=0.0, le=0.5)
    llm_rerank_noise_margin: float = Field(default=0.08, ge=0.0, le=0.5)
    llm_rerank_timeout_s: int = Field(default=20, ge=5, le=120)
    llm_rerank_min_confidence: float = Field(default=0.65, ge=0.0, le=1.0)
    llm_rerank_max_adjustment: float = Field(default=0.18, ge=0.0, le=0.5)


class PromotionSettings(BaseModel):
    """Promotion/extraction feature toggles."""

    enable_fact_extraction: bool = Field(default=True)
    enable_decision_extraction: bool = Field(default=True)
    enable_workflow_extraction: bool = Field(default=True)
    enable_open_loop_extraction: bool = Field(default=True)
    enable_profile_memory_extraction: bool = Field(default=True)


class CaptureSettings(BaseModel):
    """Capture / Input OS configuration."""

    enabled: bool = Field(default=True)
    clipboard_enabled: bool = Field(default=True)
    normalize_by_default: bool = Field(default=True)
    entity_registry_path: Optional[str] = Field(default=None)
    default_vault_inbox: str = Field(default="00_inbox")
    task_vault_dir: str = Field(default="02_tasks")
    meeting_vault_dir: str = Field(default="04_meetings")
    decision_vault_dir: str = Field(default="03_decisions")


class IndriyaComputeSettings(BaseModel):
    """Compute policy for Indriya source enrichment."""

    transcription: Literal["local_preferred", "provider_fallback", "provider_only"] = Field(
        default="local_preferred"
    )
    extraction: Literal["provider_router", "heuristic_only"] = Field(default="provider_router")
    vision: Literal["local_then_provider", "provider_only", "off"] = Field(
        default="local_then_provider"
    )
    embeddings: Literal["local_only"] = Field(default="local_only")


class IndriyaSettings(BaseModel):
    """Indriya source runtime configuration."""

    enabled: bool = Field(default=True)
    watch_interval_seconds: int = Field(default=30, ge=1, le=3600)
    browser_clip_host: str = Field(default="127.0.0.1")
    browser_clip_port: int = Field(default=8765, ge=1, le=65535)
    browser_clip_endpoint: str = Field(default="/indriya/clip")
    browser_clip_dropbox: str = Field(default="state/indriya/browser_clips")
    screenshot_dropbox: str = Field(default="state/indriya/screenshots")
    voice_note_dropbox: str = Field(default="state/indriya/voice_notes")
    file_watch_paths: list[str] = Field(default_factory=lambda: ["00_inbox"])
    compute: IndriyaComputeSettings = Field(default_factory=IndriyaComputeSettings)


class ResilienceSettings(BaseModel):
    """Provider resilience configuration."""

    providers: list[str] = Field(
        default=["openai"],
        description="List of provider names to try in order for failover",
    )
    cooldown_seconds: int = Field(
        default=60,
        ge=0,
        le=3600,
        description="Seconds to wait before retrying a failed provider",
    )
    max_retries: int = Field(
        default=3,
        ge=0,
        le=10,
        description="Maximum retry attempts per provider",
    )
    base_delay: float = Field(
        default=1.0,
        ge=0.1,
        le=30.0,
        description="Base delay in seconds for exponential backoff",
    )
    max_delay: float = Field(
        default=60.0,
        ge=1.0,
        le=300.0,
        description="Maximum delay in seconds for exponential backoff",
    )
    allow_local_echo_fallback: bool = Field(
        default=False,
        description="Allow local-echo as an implicit fallback in production-style workflows.",
    )


class ContextSettings(BaseModel):
    """Context management configuration."""

    max_tokens: int = Field(
        default=8000,
        ge=1000,
        le=128000,
        description="Maximum tokens in context before compaction",
    )
    preserve_recent: int = Field(
        default=4,
        ge=1,
        le=20,
        description="Number of recent messages to always preserve",
    )
    auto_compact: bool = Field(
        default=True,
        description="Automatically compact context when over budget",
    )
    summarize_batch_size: int = Field(
        default=6,
        ge=2,
        le=20,
        description="Number of messages to summarize at once",
    )
    sessions_dir: Optional[Path] = Field(
        default=None,
        description="Directory for session persistence (default: state_dir/sessions)",
    )
    prefer_promoted_knowledge: bool = Field(default=True)
    max_raw_evidence_items: int = Field(default=4, ge=0, le=20)
    max_promoted_items_per_type: int = Field(default=6, ge=1, le=20)
    include_provenance: bool = Field(default=True)
    omit_superseded_records: bool = Field(default=True)


class ReasoningSettings(BaseModel):
    """Reasoning and thinking configuration."""

    think_level: str = Field(
        default="off",
        description="Thinking intensity: off, low, medium, high",
    )
    reflect_every: int = Field(
        default=0,
        ge=0,
        le=20,
        description="Reflect every N turns (0 = never)",
    )
    reflect_on_tool_error: bool = Field(
        default=True,
        description="Trigger reflection after tool errors",
    )
    reflect_on_uncertainty: bool = Field(
        default=True,
        description="Trigger reflection when confidence is low",
    )


class PolicyRuleSettings(BaseModel):
    """Pattern rule settings for governed actions."""

    effect: Literal["deny", "ask", "allow"] = Field(default="ask")
    capability_pattern: str = Field(default="*")
    args_pattern: str = Field(default="*")


class PolicySettings(BaseModel):
    """Permission mode and rule configuration."""

    permission_mode: Literal["ask", "plan", "auto_edit", "bypass"] = Field(
        default="ask",
        description="Default permission mode for governed action execution",
    )
    rules: list[PolicyRuleSettings] = Field(default_factory=list)
    redact_logs: bool = Field(
        default=True,
        description="Redact PII (emails, phones, SSNs, API keys) from event log entries",
    )
    governance_enabled: bool = Field(
        default=True,
        description=(
            "Wire the live-path GovernanceGate (charter, tool policy, autonomy, "
            "data classification, kill switch, memory-read, Antahkarana ethics) "
            "into the chat agent harness"
        ),
    )
    governance_enforce: bool = Field(
        default=True,
        description=(
            "When True, governance gates actively block/escalate; when False they "
            "run in shadow mode (decisions recorded, never blocking)"
        ),
    )
    antahkarana_live: bool = Field(
        default=True,
        description=(
            "Run the Antahkarana stack (Viveka ethics + Bhava-monitor escalation + "
            "Karma feedback) inline on the live chat path"
        ),
    )
    log_retention_days: int = Field(
        default=0,
        description=(
            "Delete events and chat messages older than this many days when "
            "`sb governance retention --apply` runs. 0 disables retention (keep all)."
        ),
    )
    egress_allowlist: list[str] = Field(
        default_factory=list,
        description=(
            "Hostnames a network tool may reach. Combined with egress_default_deny "
            "this is the egress allowlist enforced at the HTTP-client layer."
        ),
    )
    egress_default_deny: bool = Field(
        default=False,
        description=(
            "When True, network egress is denied unless the host matches "
            "egress_allowlist — enforced at the HTTP client (not just arg inspection). "
            "Recommended True for multi-user/production deployments."
        ),
    )
    principal_roles: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Map of principal id (user id / email) → governance role "
            "(owner | member | guest). Drives per-principal identity scopes and the "
            "retrieval sensitivity ceiling. Principals not listed use "
            "default_principal_role."
        ),
    )
    default_principal_role: str = Field(
        default="owner",
        description=(
            "Role for principals not in principal_roles. 'owner' (single-user) grants "
            "the full toolset + CONFIDENTIAL clearance; set to 'guest' for multi-user "
            "deployments so unknown principals are read-only + PUBLIC."
        ),
    )
    identity_ttl_s: int = Field(
        default=3600,
        description="Lifetime (seconds) of a minted run-identity claim before re-mint.",
    )
