"""Parity audit — compute coverage statistics from the capability catalog."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from brain.parity.catalog import CapabilityStatus, load_catalog


@dataclass(frozen=True)
class ParityReport:
    total: int
    implemented: int
    planned: int
    stub: int
    coverage_ratio: float
    by_category: dict[str, dict[str, int]]  # {category: {status: count}}
    missing: list[str]  # names of non-implemented entries

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "implemented": self.implemented,
            "planned": self.planned,
            "stub": self.stub,
            "coverage_ratio": self.coverage_ratio,
            "by_category": self.by_category,
            "missing": self.missing,
        }


def run_parity_audit(path: Path | None = None) -> ParityReport:
    """Load catalog and compute coverage."""
    catalog = load_catalog(path)
    entries = catalog.entries

    total = len(entries)
    implemented = sum(1 for e in entries if e.status == CapabilityStatus.IMPLEMENTED)
    planned = sum(1 for e in entries if e.status == CapabilityStatus.PLANNED)
    stub = sum(1 for e in entries if e.status == CapabilityStatus.STUB)
    coverage_ratio = implemented / total if total else 0.0

    missing = [e.name for e in entries if e.status != CapabilityStatus.IMPLEMENTED]

    # Build per-category breakdown
    by_category: dict[str, dict[str, int]] = {}
    for entry in entries:
        cat = entry.category
        if cat not in by_category:
            by_category[cat] = {}
        status_key = entry.status.value
        by_category[cat][status_key] = by_category[cat].get(status_key, 0) + 1

    return ParityReport(
        total=total,
        implemented=implemented,
        planned=planned,
        stub=stub,
        coverage_ratio=coverage_ratio,
        by_category=by_category,
        missing=missing,
    )
