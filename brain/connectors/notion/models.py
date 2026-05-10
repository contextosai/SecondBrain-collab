"""Notion connector data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class IngestItem:
    """A document ready to feed into the existing ingest pipeline.

    Kept as a plain dataclass (not Pydantic) to preserve the exact
    construction semantics used by existing callers and tests.
    """

    title: str
    content: str
    source_id: str
    source_url: str
    metadata: dict[str, Any] = field(default_factory=dict)
