"""Snapshot Pydantic models and SnapshotRetriever.

The Snapshot is the canonical "brain state at a point in time" contract.
SnapshotRetriever assembles one from the live stores without modifying them.
"""

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from brain.sdk.errors import SBSchemaError
from brain.sdk.utils.logging import get_sdk_logger, new_trace_id
from brain.sdk.utils.serialization import stable_json_dumps

logger = get_sdk_logger("snapshot")

# ---------------------------------------------------------------------------
# Include presets
# ---------------------------------------------------------------------------

PRESET_SOURCES: dict[str, list[str]] = {
    "light": ["context", "events"],
    "default": ["memory", "context", "events", "ontology"],
    "full": [
        "memory",
        "context",
        "events",
        "ontology",
        "vault",
        "retrieved_documents",
        "derived_signals",
    ],
}

IncludePreset = Literal["light", "default", "full"]


# ---------------------------------------------------------------------------
# Filter model
# ---------------------------------------------------------------------------


class SnapshotFilters(BaseModel):
    """Optional filters applied during snapshot retrieval."""

    model_config = ConfigDict(populate_by_name=True)

    time_range: tuple[datetime, datetime] | None = None
    tags: list[str] = Field(default_factory=list)
    namespaces: list[str] = Field(default_factory=list)
    max_items: int = Field(default=50, ge=1)
    exclude_empty: bool = True


# ---------------------------------------------------------------------------
# Payload sub-models
# ---------------------------------------------------------------------------


class MemorySummary(BaseModel):
    recent: list[dict[str, Any]] = Field(default_factory=list)
    pinned: list[dict[str, Any]] = Field(default_factory=list)
    token_count: int = 0


class RecentEvents(BaseModel):
    events: list[dict[str, Any]] = Field(default_factory=list)
    cursor: str | None = None


class ContextSection(BaseModel):
    facts: dict[str, Any] = Field(default_factory=dict)
    preferences: list[str] = Field(default_factory=list)
    open_loops: list[str] = Field(default_factory=list)
    prior_decisions: list[str] = Field(default_factory=list)


class SnapshotPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    memory_summary: MemorySummary | None = None
    context: ContextSection | None = None
    recent_events: RecentEvents | None = None
    retrieved_documents: list[dict[str, Any]] | None = None
    derived_signals: dict[str, Any] | None = None
    ontology_context: str | None = None


# ---------------------------------------------------------------------------
# Metadata + top-level Snapshot
# ---------------------------------------------------------------------------


class SnapshotMetadata(BaseModel):
    snapshot_id: str
    schema_version: str = "v1"
    created_at: datetime
    as_of: datetime
    sources_included: list[str]
    sdk_version: str


class Snapshot(BaseModel):
    """Standard brain-state snapshot (schema_version v1)."""

    model_config = ConfigDict(populate_by_name=True)

    meta: SnapshotMetadata
    payload: SnapshotPayload

    def to_json(self, *, indent: int | None = 2) -> str:
        """Return deterministic JSON (sorted keys)."""
        return stable_json_dumps(self.model_dump(mode="json"), indent=indent)

    @classmethod
    def from_json(cls, raw: str) -> "Snapshot":
        """Deserialise and validate. Raises SBSchemaError on failure."""
        import json

        try:
            data = json.loads(raw)
            return cls.model_validate(data)
        except Exception as exc:
            raise SBSchemaError(
                f"Failed to parse snapshot JSON: {exc}",
                hint="Ensure the JSON was produced by SecondBrain SDK v1.",
            ) from exc


# ---------------------------------------------------------------------------
# SnapshotRetriever
# ---------------------------------------------------------------------------


class SnapshotRetriever:
    """Assembles a Snapshot from live stores (read-only, no side effects)."""

    def __init__(
        self,
        *,
        event_log: Any | None = None,
        memory_store: Any | None = None,
        retriever: Any | None = None,
        ontology_service: Any | None = None,
        vault_path: Any | None = None,
        antahkarana_db_path: Any | None = None,
    ) -> None:
        self._event_log = event_log
        self._memory_store = memory_store
        self._retriever = retriever
        self._ontology_service = ontology_service
        self._vault_path = vault_path
        self._antahkarana_db_path = antahkarana_db_path

    def retrieve(
        self,
        include: list[str],
        filters: SnapshotFilters,
        as_of: datetime | None,
        schema_version: str = "v1",
    ) -> Snapshot:
        trace_id = new_trace_id()
        t0 = time.monotonic()
        now = datetime.now(timezone.utc)
        effective_as_of = as_of or now

        logger.debug("snapshot.retrieve trace_id=%s include=%s", trace_id, include)

        payload = SnapshotPayload()

        if "memory" in include:
            payload.memory_summary = self._build_memory_summary(filters)

        if "context" in include:
            payload.context = self._build_context_section(filters)

        if "events" in include:
            payload.recent_events = self._build_recent_events(filters)

        if "ontology" in include:
            payload.ontology_context = self._build_ontology_context()

        if "retrieved_documents" in include or "vault" in include:
            payload.retrieved_documents = self._build_retrieved_documents(filters)

        if "derived_signals" in include:
            payload.derived_signals = self._build_derived_signals()

        if "cognitive" in include:
            payload = payload.model_copy(
                update={"cognitive": self._build_cognitive_section(filters)}
            )

        from brain import __version__

        payload_dict = payload.model_dump(mode="json")
        snapshot_id = self._build_snapshot_id(payload_dict)

        meta = SnapshotMetadata(
            snapshot_id=snapshot_id,
            schema_version=schema_version,
            created_at=now,
            as_of=effective_as_of,
            sources_included=include,
            sdk_version=__version__,
        )

        elapsed = round((time.monotonic() - t0) * 1000)
        logger.debug(
            "snapshot.done trace_id=%s snapshot_id=%s duration_ms=%d",
            trace_id,
            snapshot_id,
            elapsed,
        )

        return Snapshot(meta=meta, payload=payload)

    # ------------------------------------------------------------------
    # Section builders — each returns None gracefully on any error
    # ------------------------------------------------------------------

    def _build_memory_summary(self, filters: SnapshotFilters) -> MemorySummary | None:
        if self._memory_store is None:
            return None
        try:
            limit = filters.max_items
            recent_raw = self._memory_store.ltm_list(sort="recency", limit=limit)
            pinned_raw = self._memory_store.ltm_list(sort="importance", limit=limit)
            pinned_raw = [m for m in pinned_raw if getattr(m, "pinned", False)]

            def _mem_to_dict(m: Any) -> dict[str, Any]:
                if hasattr(m, "model_dump"):
                    return m.model_dump(mode="json")
                if hasattr(m, "__dict__"):
                    return {k: v for k, v in m.__dict__.items() if not k.startswith("_")}
                return dict(m)

            recent = [_mem_to_dict(m) for m in recent_raw[:limit]]
            pinned = [_mem_to_dict(m) for m in pinned_raw[:limit]]
            token_count = sum(len(str(m.get("content", ""))) // 4 for m in recent)
            return MemorySummary(recent=recent, pinned=pinned, token_count=token_count)
        except Exception as exc:
            logger.warning("memory_summary unavailable: %s", exc)
            return None

    def _build_context_section(self, filters: SnapshotFilters) -> ContextSection | None:
        try:
            from brain.config import get_settings
            from brain.open_loops import scan_open_loops

            settings = get_settings()
            vault = Path(self._vault_path or settings.paths.vault)
            open_loops = []
            try:
                items = scan_open_loops(vault)
                open_loops = [i.get("text", str(i)) for i in items[: filters.max_items]]
            except Exception:
                pass

            return ContextSection(open_loops=open_loops)
        except Exception as exc:
            logger.warning("context_section unavailable: %s", exc)
            return None

    def _build_recent_events(self, filters: SnapshotFilters) -> RecentEvents | None:
        if self._event_log is None:
            return None
        try:
            limit = filters.max_items
            events = self._event_log.get_recent_events(limit=limit)
            return RecentEvents(events=events)
        except Exception as exc:
            logger.warning("recent_events unavailable: %s", exc)
            return None

    def _build_ontology_context(self) -> str | None:
        if self._ontology_service is None:
            return None
        try:
            return self._ontology_service.schema_prompt_context()
        except Exception as exc:
            logger.warning("ontology_context unavailable: %s", exc)
            return None

    def _build_retrieved_documents(self, filters: SnapshotFilters) -> list[dict[str, Any]] | None:
        # Without a query we can't do meaningful retrieval — return empty list so the
        # section is present in the payload but empty (signals vault is wired up).
        if self._retriever is None:
            return None
        return []

    def _build_derived_signals(self) -> dict[str, Any] | None:
        return {}

    def _build_cognitive_section(self, filters: SnapshotFilters) -> dict[str, Any] | None:
        try:
            from brain.sdk.cognitive import CognitiveClient

            return (
                CognitiveClient.local(db_path=self._antahkarana_db_path)
                .snapshot(trace_limit=filters.max_items)
                .model_dump(mode="json")
            )
        except Exception as exc:
            logger.warning("cognitive_section unavailable: %s", exc)
            return None

    def _build_snapshot_id(self, payload_dict: dict[str, Any]) -> str:
        """SHA-256 of the deterministic JSON payload."""
        raw = stable_json_dumps(payload_dict)
        return hashlib.sha256(raw.encode()).hexdigest()
