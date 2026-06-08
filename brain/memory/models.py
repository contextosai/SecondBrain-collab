"""Typed data models for the memory subsystem."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

# Semantic relation types for MemoryLink.link_type
# derives  — document/source produced this memory (structural containment)
# updates  — this memory supersedes a prior one (version chain)
# extends  — this memory elaborates another without replacing it
MEMORY_RELATION_DERIVES: Final = "derives"
MEMORY_RELATION_UPDATES: Final = "updates"
MEMORY_RELATION_EXTENDS: Final = "extends"
MEMORY_RELATION_TYPES: Final = frozenset(
    {
        MEMORY_RELATION_DERIVES,
        MEMORY_RELATION_UPDATES,
        MEMORY_RELATION_EXTENDS,
    }
)

# --- Trust feedback loop (migration 008) ---
# A memory's trust score is a Bayesian estimate of "how often was this memory
# actually useful when retrieved", from helpful/unhelpful feedback counts. It is
# always *derived* from the two counters — never stored — so it cannot drift.
#
# A pseudo-count prior (weight TRUST_PRIOR_WEIGHT centred on TRUST_PRIOR_MEAN)
# means an unrated memory scores exactly TRUST_PRIOR_MEAN (0.5) and a single
# vote nudges it by ~0.1 rather than swinging it to 0 or 1. With more evidence
# the score asymptotes toward the observed helpful ratio.
TRUST_PRIOR_MEAN: Final = 0.5
TRUST_PRIOR_WEIGHT: Final = 4.0


def compute_trust_score(
    helpful_count: int,
    unhelpful_count: int,
    *,
    prior_mean: float = TRUST_PRIOR_MEAN,
    prior_weight: float = TRUST_PRIOR_WEIGHT,
) -> float:
    """Bayesian trust estimate in [0, 1] from helpful/unhelpful feedback counts.

    Returns ``prior_mean`` exactly when there is no feedback, so unrated
    memories are neutral and rank as they did before any feedback existed.
    """
    helpful = max(0, int(helpful_count))
    unhelpful = max(0, int(unhelpful_count))
    total = helpful + unhelpful
    return (helpful + prior_mean * prior_weight) / (total + prior_weight)


# --- Correction-driven retirement (the article: "stale memory is more dangerous
# than no memory; corrections should decay memory") ---
# A memory that is repeatedly corrected should become recall-ineligible, not just
# rank lower. The gate is deliberately conservative so a single (or malicious,
# cf. MINJA) downvote can't retire good memory: it needs a corroborated, strongly
# net-negative correction signal. Pinned/static ("verified") memories are exempt —
# a repeatedly-corrected verified fact is a real conflict for human review, not
# something to silently retire. Retirement is reversible (status → active) and
# audited, so erring slightly eager is safe.
CORRECTION_RETIREMENT_TRUST_FLOOR: Final = 0.25
CORRECTION_RETIREMENT_MIN_FEEDBACK: Final = 3


# --- Situation-aware memory (the article's core innovation) ---
# "Memory retrieval must be keyed to the current situation, not just query
# similarity. Situation = Context + Intent + Goal." A memory carries a
# situation_index (the facets under which it is valid); retrieval builds the
# current situation and ranks memories higher when the two agree. The same query
# then surfaces different memories in routine vs incident vs offboarding contexts.
SITUATION_FACETS: Final = ("purpose", "domain", "risk_class", "operating_window")


def normalize_situation(situation: dict[str, Any] | None) -> dict[str, str]:
    """Lower-case, string-coerce, and drop empty facets from a situation map."""
    if not situation:
        return {}
    out: dict[str, str] = {}
    for key, value in situation.items():
        if value is None:
            continue
        norm_key = str(key).strip().lower()
        norm_value = str(value).strip().lower()
        if norm_key and norm_value:
            out[norm_key] = norm_value
    return out


def situation_match(
    memory_situation: dict[str, Any] | None,
    current_situation: dict[str, Any] | None,
) -> float:
    """Score how well a memory's situation_index fits the current situation, in [0, 1].

    Returns the neutral 0.5 when there is no situational signal to compare —
    either side empty, or no overlapping facets — so unsituated memories and
    situation-free retrievals rank exactly as they did before this feature.
    Over the facets the current situation specifies *and* the memory also
    declares: full agreement → 1.0, full conflict → 0.0.
    """
    cur = normalize_situation(current_situation)
    mem = normalize_situation(memory_situation)
    if not cur or not mem:
        return 0.5
    score = 0
    considered = 0
    for facet, wanted in cur.items():
        if facet not in mem:
            continue
        considered += 1
        score += 1 if mem[facet] == wanted else -1
    if considered == 0:
        return 0.5
    raw = score / considered  # [-1, 1]
    return (raw + 1.0) / 2.0  # [0, 1]


# --- Domain-specific freshness TTLs (the article: "incident status: minutes;
# policy: months; break-glass grant: hours") ---
# Volatile domains expire fast so stale state cannot dominate recall ("stale
# memory is more dangerous than no memory"); everything else (absent from the
# map) has no auto-TTL and persists. Applied at capture to set forget_after when
# the caller did not, then enforced by the existing _is_live / forget_after path
# (an expired memory surfaces as retired:expired in the RecallManifest).
_HOUR: Final = 3600
_DAY: Final = 24 * 3600
DEFAULT_DOMAIN_TTLS: Final[dict[str, int]] = {
    "incident": 6 * _HOUR,
    "break_glass": 8 * _HOUR,
    "break-glass": 8 * _HOUR,
    "session": 1 * _DAY,
    "ephemeral": 1 * _DAY,
    "working": 1 * _DAY,
}


def ttl_for_domain(domain: str | None, *, overrides: dict[str, int] | None = None) -> int | None:
    """Return the auto-expiry TTL (seconds) for a domain, or None to persist.

    Only the volatile domains in :data:`DEFAULT_DOMAIN_TTLS` (or ``overrides``)
    get a TTL; any unlisted domain returns None and never auto-expires.
    """
    if not domain:
        return None
    table = {**DEFAULT_DOMAIN_TTLS, **(overrides or {})}
    return table.get(str(domain).strip().lower())


def freshness_fraction(age_seconds: float, ttl_seconds: float | None) -> float:
    """How far a volatile memory has aged through its TTL window, clamped to [0, 1].

    0.0 = brand new, 1.0 = at/over its TTL. Returns 0.0 (fully fresh, no decay)
    when there is no TTL — the basis for the soft ``freshness(age, domain_ttl)``
    ranking term that lets volatile memory fade *before* it hard-expires.
    """
    if not ttl_seconds or ttl_seconds <= 0:
        return 0.0
    return max(0.0, min(1.0, float(age_seconds) / float(ttl_seconds)))


# High-precision lexical signals → operating_window. Deterministic and symmetric:
# applied to memory *content* at capture and to the *query* at retrieval, so an
# incident-flavoured memory and an incident-flavoured query match without an LLM.
# Ordinary text matches nothing → no operating_window → neutral (no behaviour change).
# First category with any matching token wins (ordered by specificity).
_SITUATION_TEXT_SIGNALS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "incident",
        (
            "sev-1",
            "sev1",
            "sev 1",
            "sev-2",
            "sev2",
            "break-glass",
            "break glass",
            "breakglass",
            "outage",
            "incident",
            "pager",
            "on-call",
            "oncall",
            "emergency access",
            "emergency",
        ),
    ),
    (
        "offboarding",
        ("offboard", "offboarding", "off-boarding", "deprovision", "termination", "last day"),
    ),
    (
        "audit",
        ("attestation", "access review", "compliance review", "audit"),
    ),
)


def infer_situation_from_text(text: str) -> dict[str, str]:
    """Deterministically infer an ``operating_window`` facet from free text.

    Used symmetrically on memory content (at capture) and the query (at
    retrieval). Returns ``{}`` for ordinary text so it stays neutral.
    """
    if not text:
        return {}
    lowered = str(text).lower()
    for window, tokens in _SITUATION_TEXT_SIGNALS:
        if any(token in lowered for token in tokens):
            return {"operating_window": window}
    return {}


def infer_situation_index(
    *, category: str = "", entities: list[str] | None = None, content: str = ""
) -> dict[str, str]:
    """Deterministic baseline situation_index for a new memory.

    The memory's category is its ``domain``; an ``operating_window`` is added when
    the content carries a clear lexical signal (incident / offboarding / audit).
    Richer facets (purpose, risk_class) are left to explicit callers or a future
    classifier rather than guessed unreliably.
    """
    _ = entities
    sit: dict[str, str] = {}
    cat = str(category or "").strip().lower()
    if cat:
        sit["domain"] = cat
    sit.update(infer_situation_from_text(content))
    return sit


def should_retire_for_corrections(
    *,
    status: str,
    pinned: bool,
    is_static: bool,
    helpful_count: int,
    unhelpful_count: int,
    trust_floor: float = CORRECTION_RETIREMENT_TRUST_FLOOR,
    min_feedback: int = CORRECTION_RETIREMENT_MIN_FEEDBACK,
) -> bool:
    """Return True when a memory's corrections warrant auto-retirement.

    Fires only for an *active*, non-pinned, non-static memory that has at least
    ``min_feedback`` total votes and a trust score below ``trust_floor``. With the
    default 0.5 prior that requires roughly five net corrections — corrected
    memory becomes ineligible, but isolated downvotes do not.
    """
    if status != "active":
        return False
    if pinned or is_static:
        return False
    if (int(helpful_count) + int(unhelpful_count)) < int(min_feedback):
        return False
    return compute_trust_score(helpful_count, unhelpful_count) < float(trust_floor)


@dataclass(frozen=True)
class WorkingMemoryItem:
    session_id: str
    memory_type: str
    key: str
    content: str
    confidence: float = 0.5
    metadata: dict[str, Any] = field(default_factory=dict)
    turn_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    expires_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "memory_type": self.memory_type,
            "key": self.key,
            "content": self.content,
            "confidence": self.confidence,
            "metadata": dict(self.metadata),
            "turn_id": self.turn_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True)
class Episode:
    episode_id: str
    episode_type: str
    session_id: str | None = None
    trace_id: str | None = None
    title: str | None = None
    summary: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "episode_type": self.episode_type,
            "session_id": self.session_id,
            "trace_id": self.trace_id,
            "title": self.title,
            "summary": self.summary,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class EpisodicEvent:
    event_id: str
    episode_id: str
    ts: str
    seq_no: int
    event_type: str
    actor: str
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)
    entities: list[str] = field(default_factory=list)
    session_id: str | None = None
    trace_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    # Access counters (migration 006). Incremented explicitly via
    # MemoryStore.ee_touch_access(); never bumped on read by ee_get/ee_list.
    access_count: int = 0
    last_accessed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "episode_id": self.episode_id,
            "ts": self.ts,
            "seq_no": self.seq_no,
            "event_type": self.event_type,
            "actor": self.actor,
            "summary": self.summary,
            "detail": dict(self.detail),
            "entities": list(self.entities),
            "session_id": self.session_id,
            "trace_id": self.trace_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "access_count": self.access_count,
            "last_accessed_at": self.last_accessed_at,
        }


@dataclass(frozen=True)
class LongTermMemory:
    memory_id: str
    status: str
    category: str
    content: str
    content_hash: str
    importance: float = 0.5
    access_count: int = 0
    # Feedback counters (migration 008) — drive the derived ``trust_score``.
    helpful_count: int = 0
    unhelpful_count: int = 0
    pinned: bool = False
    source_type: str = "system_derived"
    source_episode_ids: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    # Situation index (migration 009): facets under which this memory is valid
    # (e.g. {"domain": "access", "operating_window": "incident"}). Empty = unsituated.
    situation_index: dict[str, str] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None
    last_accessed_at: str | None = None
    # --- Lifecycle & tier fields (migration 046) ---
    # is_static: permanent facts (name, invariants, preferences). Never expire.
    # Contrast with dynamic memories which are recently learned / evolving state.
    is_static: bool = False
    # Soft-delete: mark as forgotten without destroying audit trail
    is_forgotten: bool = False
    forget_after: str | None = None  # ISO timestamp — memory auto-expires after this
    forget_reason: str | None = None
    # Version chain: parent_memory_id → root_memory_id track belief evolution
    parent_memory_id: str | None = None
    root_memory_id: str | None = None
    is_latest: bool = True  # False once a newer version supersedes this

    @property
    def trust_score(self) -> float:
        """Derived Bayesian trust from helpful/unhelpful feedback (0.5 when unrated)."""
        return compute_trust_score(self.helpful_count, self.unhelpful_count)

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "status": self.status,
            "category": self.category,
            "content": self.content,
            "content_hash": self.content_hash,
            "importance": self.importance,
            "access_count": self.access_count,
            "helpful_count": self.helpful_count,
            "unhelpful_count": self.unhelpful_count,
            "trust_score": round(self.trust_score, 6),
            "pinned": self.pinned,
            "source_type": self.source_type,
            "source_episode_ids": list(self.source_episode_ids),
            "entities": list(self.entities),
            "metadata": dict(self.metadata),
            "situation_index": dict(self.situation_index),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_accessed_at": self.last_accessed_at,
            "is_static": self.is_static,
            "is_forgotten": self.is_forgotten,
            "forget_after": self.forget_after,
            "forget_reason": self.forget_reason,
            "parent_memory_id": self.parent_memory_id,
            "root_memory_id": self.root_memory_id,
            "is_latest": self.is_latest,
        }


@dataclass(frozen=True)
class SourceEvidenceUnit:
    evidence_id: str
    source_type: str
    source_ref: str
    anchor: str
    content: str
    content_hash: str
    chunk_index: int = 0
    chunk_count: int = 1
    session_id: str | None = None
    trace_id: str | None = None
    artifact_id: str | None = None
    capture_id: str | None = None
    event_id: str | None = None
    role: str | None = None
    entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None
    source_created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "anchor": self.anchor,
            "content": self.content,
            "content_hash": self.content_hash,
            "chunk_index": self.chunk_index,
            "chunk_count": self.chunk_count,
            "session_id": self.session_id,
            "trace_id": self.trace_id,
            "artifact_id": self.artifact_id,
            "capture_id": self.capture_id,
            "event_id": self.event_id,
            "role": self.role,
            "entities": list(self.entities),
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "source_created_at": self.source_created_at,
        }


@dataclass(frozen=True)
class MemoryLink:
    link_id: str
    from_id: str
    to_id: str
    link_type: str
    created_at: str | None = None
    updated_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "link_id": self.link_id,
            "from_id": self.from_id,
            "to_id": self.to_id,
            "link_type": self.link_type,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class MemorySearchResult:
    memory_id: str
    score: float
    source: str
    content: str
    category: str
    status: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "score": self.score,
            "source": self.source,
            "content": self.content,
            "category": self.category,
            "status": self.status,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SourceEvidenceSearchResult:
    evidence_id: str
    source_ref: str
    anchor: str
    score: float
    match_type: str
    neighbor_span: tuple[int, int] | None
    why_used: str
    content: str
    source_type: str
    chunk_index: int
    entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "source_ref": self.source_ref,
            "anchor": self.anchor,
            "score": self.score,
            "match_type": self.match_type,
            "neighbor_span": list(self.neighbor_span) if self.neighbor_span else None,
            "why_used": self.why_used,
            "content": self.content,
            "source_type": self.source_type,
            "chunk_index": self.chunk_index,
            "entities": list(self.entities),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class RecallManifestEntry:
    """One line of a RecallManifest: a memory and why it was admitted/withheld."""

    memory_id: str
    reason: str
    score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"memory_id": self.memory_id, "reason": self.reason}
        if self.score is not None:
            out["score"] = round(float(self.score), 6)
        return out


@dataclass(frozen=True)
class RecallManifest:
    """Audit of a single recall: what entered context, what was withheld, what is retired.

    Operationalises the recall-governance discipline — every retrieval can answer
    "why is this memory here, and why is that one not?" Maps the three article
    buckets: ``included`` (admitted), ``excluded`` (gated/ranked/budget out, still
    live), ``retired`` (forgotten or TTL-expired — considered but no longer valid).
    """

    run_id: str = ""
    included: list[RecallManifestEntry] = field(default_factory=list)
    excluded: list[RecallManifestEntry] = field(default_factory=list)
    retired: list[RecallManifestEntry] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        return {
            "included": len(self.included),
            "excluded": len(self.excluded),
            "retired": len(self.retired),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "counts": self.counts,
            "included": [entry.to_dict() for entry in self.included],
            "excluded": [entry.to_dict() for entry in self.excluded],
            "retired": [entry.to_dict() for entry in self.retired],
        }


@dataclass(frozen=True)
class RecallMetrics:
    """Per-recall health metrics — the article's recall-quality monitoring signals.

    Computed deterministically from one recall's manifest + scoring components, so
    an operator can see whether a query surfaced trustworthy, situation-fit,
    non-contradictory memory rather than stale or conflicting state.
    """

    included: int = 0
    excluded: int = 0
    retired: int = 0
    mean_trust: float = 0.0
    # Fraction of *included* memories with a net-negative track record (trust < 0.5)
    # — surfacing those is a "stale read" in the article's sense.
    stale_read_rate: float = 0.0
    # Fraction of *included* memories carrying an open contradiction.
    contradiction_rate: float = 0.0
    # Mean situation_match of included memories (0.5 neutral; >0.5 = situation fit).
    situation_fit: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "included": self.included,
            "excluded": self.excluded,
            "retired": self.retired,
            "mean_trust": round(self.mean_trust, 6),
            "stale_read_rate": round(self.stale_read_rate, 6),
            "contradiction_rate": round(self.contradiction_rate, 6),
            "situation_fit": round(self.situation_fit, 6),
        }


def compute_recall_metrics(
    included_components: list[dict[str, Any]],
    *,
    excluded_count: int = 0,
    retired_count: int = 0,
) -> RecallMetrics:
    """Build :class:`RecallMetrics` from the included memories' scoring components.

    Each entry in ``included_components`` is a per-memory score-component dict
    (as produced by the retriever) carrying ``trust_score``, ``contradiction_count``
    and ``situation_match``. Rates are over the included set; an empty recall
    yields all-zero rates.
    """
    n = len(included_components)
    if n == 0:
        return RecallMetrics(included=0, excluded=excluded_count, retired=retired_count)
    trusts = [float(row.get("trust_score", 0.5)) for row in included_components]
    sits = [float(row.get("situation_match", 0.5)) for row in included_components]
    stale = sum(1 for t in trusts if t < 0.5)
    contradicting = sum(
        1 for row in included_components if float(row.get("contradiction_count", 0)) > 0
    )
    return RecallMetrics(
        included=n,
        excluded=excluded_count,
        retired=retired_count,
        mean_trust=sum(trusts) / n,
        stale_read_rate=stale / n,
        contradiction_rate=contradicting / n,
        situation_fit=sum(sits) / n,
    )


@dataclass(frozen=True)
class MemoryContext:
    items: list[LongTermMemory | WorkingMemoryItem | SourceEvidenceUnit] = field(
        default_factory=list
    )
    formatted_text: str = ""
    token_estimate: int = 0
    debug: dict[str, Any] = field(default_factory=dict)
    manifest: RecallManifest | None = None
    metrics: RecallMetrics | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "formatted_text": self.formatted_text,
            "token_estimate": self.token_estimate,
            "debug": dict(self.debug),
            "manifest": self.manifest.to_dict() if self.manifest is not None else None,
            "metrics": self.metrics.to_dict() if self.metrics is not None else None,
        }
