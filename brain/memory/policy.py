"""Governance policy for memory promotion and retrieval."""

from __future__ import annotations

from dataclasses import dataclass

from brain.config import MemorySettings


@dataclass(frozen=True)
class MemoryPolicy:
    """Small policy wrapper around memory settings."""

    settings: MemorySettings

    def include_status(self, status: str) -> bool:
        if status == "active":
            return True
        if status == "pending":
            return bool(self.settings.include_pending_in_context)
        return False

    def can_auto_promote(self, category: str, *, source_type: str, confidence: float) -> bool:
        allowed = {c.strip().lower() for c in self.settings.auto_promote_categories}
        if category.lower() not in allowed:
            return False
        if category.lower() == "preference":
            return source_type == "user_stated" and confidence >= 0.8
        return confidence >= 0.85

    def new_memory_status(self, category: str, *, source_type: str, confidence: float) -> str:
        if self.can_auto_promote(category, source_type=source_type, confidence=confidence):
            return "active"
        return "pending"
