"""Core data models for the Input OS capture/normalization pipeline."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SourceType(str, Enum):
    """How the content entered SecondBrain."""

    CLI_TEXT = "cli_text"
    STDIN = "stdin"
    CLIPBOARD = "clipboard"
    FILE = "file"
    URL = "url"
    TRANSCRIPT = "transcript"
    EMAIL = "email"
    APPLE_MAIL = "apple_mail"
    APPLE_CALENDAR_EVENT = "apple_calendar_event"
    APPLE_MEETING_CONTEXT = "apple_meeting_context"
    APPLE_REMINDER = "apple_reminder"
    MOBILE_NOTE = "mobile_note"
    VOICE_NOTE = "voice_note"
    BROWSER_CLIP = "browser_clip"
    SCREENSHOT = "screenshot"


class UserIntent(str, Enum):
    """User-declared intent at capture time."""

    NOTE = "note"
    MEETING = "meeting"
    REFERENCE = "reference"
    DECISION = "decision"
    IDEA = "idea"
    TASK = "task"
    UNKNOWN = "unknown"


class CaptureStatus(str, Enum):
    """Pipeline processing status."""

    RECEIVED = "received"
    PERSISTED = "persisted"
    CLASSIFIED = "classified"
    NORMALIZED = "normalized"
    INDEXED = "indexed"
    FAILED = "failed"
    DUPLICATE = "duplicate"
    REPLACED = "replaced"  # the source file has a newer version


class RoutingDecision(str, Enum):
    """How a capture should flow through distillation and retrieval."""

    DROP = "drop"
    RAW_ONLY = "raw_only"
    DISTILL = "distill"
    PROMOTE = "promote"


class PromotionState(str, Enum):
    """Lifecycle state for memory promotion."""

    NONE = "none"
    CANDIDATE = "candidate"
    PROMOTED = "promoted"
    DEMOTED = "demoted"
    CONFLICTED = "conflicted"


class NoteType(str, Enum):
    """Classification of a normalized note."""

    MEETING = "meeting"
    NOTE = "note"
    DECISION = "decision"
    TASK = "task"
    REFERENCE = "reference"
    IDEA = "idea"
    DRAFT_SEED = "draft_seed"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_capture_id() -> str:
    return f"cap_{uuid4().hex}"


def _make_note_id() -> str:
    return f"note_{uuid4().hex}"


def compute_text_checksum(text: str) -> str:
    """SHA-256 hex digest of the raw text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# RawCapture
# ---------------------------------------------------------------------------


class RawCapture(BaseModel):
    """Universal capture envelope.  Every input source produces one of these."""

    capture_id: str = Field(default_factory=_make_capture_id)
    captured_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_type: SourceType
    source_ref: str | None = None
    title_hint: str | None = None
    raw_text: str | None = None
    attachment_paths: list[str] = Field(default_factory=list)
    mime_type: str | None = None
    tags: list[str] = Field(default_factory=list)
    project_hint: str | None = None
    people_hint: list[str] = Field(default_factory=list)
    user_intent: UserIntent = UserIntent.UNKNOWN
    metadata: dict[str, Any] = Field(default_factory=dict)
    checksum: str | None = None
    status: CaptureStatus = CaptureStatus.RECEIVED
    failure_reason: str | None = None
    routing_decision: RoutingDecision = RoutingDecision.RAW_ONLY
    promotion_state: PromotionState = PromotionState.NONE
    utility_score: float = 0.0
    trust_score: float = 0.0
    durability_score: float = 0.0
    novelty_score: float = 0.0
    routing_reasons: list[str] = Field(default_factory=list)

    def compute_checksum(self) -> str | None:
        """Compute and cache checksum from raw_text."""
        if self.raw_text:
            self.checksum = compute_text_checksum(self.raw_text)
        return self.checksum


class DistilledArtifactType(str, Enum):
    """Typed artifacts created during distillation."""

    FACT = "fact"
    PREFERENCE = "preference"
    OPEN_LOOP = "open_loop"
    EPISODE_SUMMARY = "episode_summary"
    KNOWLEDGE_ASSET_CANDIDATE = "knowledge_asset_candidate"
    TIMELINE_EVENT = "timeline_event"
    CODE_LEARNING = "code_learning"
    CLAIM = "claim"
    CONFLICT = "conflict"


def _make_artifact_id() -> str:
    return f"art_{uuid4().hex}"


class DistilledArtifact(BaseModel):
    """Structured artifact extracted from a capture."""

    artifact_id: str = Field(default_factory=_make_artifact_id)
    capture_id: str
    artifact_type: DistilledArtifactType
    title: str
    body: str
    confidence: float = 0.5
    utility_score: float = 0.0
    trust_score: float = 0.0
    durability_score: float = 0.0
    novelty_score: float = 0.0
    entities: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class OpenLoopStatus(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    CONFLICTED = "conflicted"


def _make_open_loop_id() -> str:
    return f"loop_{uuid4().hex}"


class OpenLoopItem(BaseModel):
    """First-class open loop item for runtime retrieval."""

    open_loop_id: str = Field(default_factory=_make_open_loop_id)
    capture_id: str | None = None
    artifact_id: str | None = None
    title: str
    body: str
    status: OpenLoopStatus = OpenLoopStatus.OPEN
    owner: str | None = None
    due_hint: str | None = None
    priority: float = 0.5
    entities: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# NormalizedNote
# ---------------------------------------------------------------------------


class NormalizedNote(BaseModel):
    """Output of the normalization pipeline.  Maps to a vault markdown file."""

    note_id: str = Field(default_factory=_make_note_id)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    note_type: NoteType
    title: str
    summary: str | None = None
    body_markdown: str
    source_capture_id: str
    source_refs: list[str] = Field(default_factory=list)
    related_note_ids: list[str] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)
    people: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    action_items: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    confidence: float | None = None
    vault_path: str | None = None
