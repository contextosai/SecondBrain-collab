"""Evidence links for promoted knowledge."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EvidenceLink(BaseModel):
    evidence_id: str
    target_type: str
    target_id: str
    artifact_id: str | None = None
    segment_id: str | None = None
    evidence_rank: int = 1
    evidence_role: str = "support"
    quote_text: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
