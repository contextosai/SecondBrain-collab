"""Evidence bundle types for refined context compilation."""

from __future__ import annotations

from pydantic import BaseModel, Field


class EvidenceItem(BaseModel):
    source_path: str
    anchor: str
    text: str
    score: float = 0.0


class EvidenceBundle(BaseModel):
    items: list[EvidenceItem] = Field(default_factory=list)
    token_estimate: int = 0
