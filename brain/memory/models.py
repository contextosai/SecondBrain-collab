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
    pinned: bool = False
    source_type: str = "system_derived"
    source_episode_ids: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "status": self.status,
            "category": self.category,
            "content": self.content,
            "content_hash": self.content_hash,
            "importance": self.importance,
            "access_count": self.access_count,
            "pinned": self.pinned,
            "source_type": self.source_type,
            "source_episode_ids": list(self.source_episode_ids),
            "entities": list(self.entities),
            "metadata": dict(self.metadata),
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
class MemoryContext:
    items: list[LongTermMemory | WorkingMemoryItem | SourceEvidenceUnit] = field(
        default_factory=list
    )
    formatted_text: str = ""
    token_estimate: int = 0
    debug: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "formatted_text": self.formatted_text,
            "token_estimate": self.token_estimate,
            "debug": dict(self.debug),
        }
