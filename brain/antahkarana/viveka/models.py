"""Viveka layer — data models."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class VivekaCheck:
    """Result of a single ethical check."""

    name: str
    passed: bool
    concern: str = ""


@dataclass
class VivekaVerdict:
    """Aggregate verdict from the Viveka ethics gate."""

    approved: bool
    checks: list[VivekaCheck] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)
