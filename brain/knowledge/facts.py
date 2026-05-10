"""Typed fact records for promoted knowledge."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class FactRecord(BaseModel):
    fact_id: str
    namespace: str | None = None
    subject: str
    predicate: str
    object_text: str
    canonical_text: str
    confidence: float = 0.5
    validity_start: str | None = None
    validity_end: str | None = None
    last_verified_at: str | None = None
    superseded_by: str | None = None
    source_priority: float = 0.5
    metadata_json: dict[str, Any] = Field(default_factory=dict)
