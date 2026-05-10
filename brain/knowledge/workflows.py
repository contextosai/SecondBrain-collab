"""Workflow asset model."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class WorkflowAsset(BaseModel):
    workflow_id: str
    title: str
    workflow_type: str | None = None
    trigger_patterns: list[str] = Field(default_factory=list)
    steps_markdown: str | None = None
    steps_json: list[dict[str, Any]] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    confidence: float = 0.5
    validity_start: str | None = None
    validity_end: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
