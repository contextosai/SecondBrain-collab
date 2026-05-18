"""Friction finding dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    HIGH = "high"

    @property
    def rank(self) -> int:
        return _RANK[self]


_RANK: dict[Severity, int] = {
    Severity.INFO: 1,
    Severity.WARNING: 2,
    Severity.HIGH: 3,
}


@dataclass(slots=True)
class FrictionFinding:
    """A single accumulating-issue signal."""

    probe: str
    severity: Severity
    summary: str
    detail: str = ""
    count: int = 0
    suggested_action: str = ""
    artifacts: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass(slots=True)
class FrictionReport:
    findings: list[FrictionFinding]
    scanned_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def count(self) -> int:
        return len(self.findings)

    @property
    def high_count(self) -> int:
        return sum(1 for f in self.findings if f.severity is Severity.HIGH)

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity is Severity.WARNING)

    def filter(self, min_severity: Severity) -> "FrictionReport":
        return FrictionReport(
            findings=[f for f in self.findings if f.severity.rank >= min_severity.rank],
            scanned_at=self.scanned_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned_at": self.scanned_at,
            "count": self.count,
            "high": self.high_count,
            "warning": self.warning_count,
            "findings": [f.to_dict() for f in self.findings],
        }
