"""File-backed retrieval profile overrides."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class RetrievalProfile(BaseModel):
    top_k: int = Field(default=5, ge=1, le=50)
    vector_weight: float = Field(default=0.7, ge=0.0, le=1.0)


def load_retrieval_profile(
    path: Path,
    *,
    default_top_k: int,
    default_vector_weight: float,
) -> RetrievalProfile:
    payload = {
        "top_k": default_top_k,
        "vector_weight": default_vector_weight,
    }
    if path.exists():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            payload.update(loaded)
    return RetrievalProfile.model_validate(payload)
