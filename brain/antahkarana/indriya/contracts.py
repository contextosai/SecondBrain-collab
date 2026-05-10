"""Contracts for the operational Indriya source runtime."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


SourceStatus = Literal["idle", "running", "ok", "degraded", "error", "disabled"]


class ComputePolicy(BaseModel):
    """Planner- and runtime-facing compute policy for Indriya enrichment."""

    transcription: Literal["local_preferred", "provider_fallback", "provider_only"] = (
        "local_preferred"
    )
    extraction: Literal["provider_router", "heuristic_only"] = "provider_router"
    vision: Literal["local_then_provider", "provider_only", "off"] = "local_then_provider"
    embeddings: Literal["local_only"] = "local_only"


class SourceProfile(BaseModel):
    """Built-in Indriya source profile."""

    profile_id: str
    display_name: str
    source_kind: str
    description: str
    config: dict[str, Any] = Field(default_factory=dict)
    default_enabled: bool = False


class IndriyaSourceConfig(BaseModel):
    """Persisted source configuration."""

    source_id: str
    profile_id: str
    display_name: str
    source_kind: str
    enabled: bool = False
    config: dict[str, Any] = Field(default_factory=dict)
    compute: ComputePolicy = Field(default_factory=ComputePolicy)


class IndriyaSourceState(IndriyaSourceConfig):
    """Current source state and last-known runtime metadata."""

    status: SourceStatus = "idle"
    last_run_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None
    items_seen: int = 0
    items_ingested: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None


class IndriyaRunResult(BaseModel):
    """Outcome of one source execution wave."""

    source_id: str
    profile_id: str
    status: SourceStatus
    items_seen: int = 0
    items_ingested: int = 0
    errors: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
