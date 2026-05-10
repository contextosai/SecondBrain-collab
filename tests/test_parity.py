"""Tests for brain.parity — catalog and audit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.parity.catalog import (
    CapabilityEntry,
    CapabilityStatus,
    CapabilityCatalog,
    load_catalog,
    save_catalog,
)
from brain.parity.audit import run_parity_audit, ParityReport


# ---------------------------------------------------------------------------
# CapabilityEntry
# ---------------------------------------------------------------------------


def test_capability_entry_to_dict_roundtrip():
    """CapabilityEntry.to_dict() roundtrips through from_dict()."""
    entry = CapabilityEntry(
        name="kernel.run_context",
        category="kernel",
        status=CapabilityStatus.IMPLEMENTED,
        description="Per-request state",
        source_hint="brain/kernel/run_context.py",
        added="2025-01-01",
    )
    restored = CapabilityEntry.from_dict(entry.to_dict())
    assert restored.name == entry.name
    assert restored.category == entry.category
    assert restored.status == entry.status
    assert restored.description == entry.description


def test_capability_entry_to_dict_status_is_string():
    """to_dict() serialises status as its string value."""
    entry = CapabilityEntry(name="x", category="c", status=CapabilityStatus.PLANNED)
    d = entry.to_dict()
    assert d["status"] == "planned"


# ---------------------------------------------------------------------------
# CapabilityCatalog
# ---------------------------------------------------------------------------


def _make_catalog() -> CapabilityCatalog:
    return CapabilityCatalog(
        [
            CapabilityEntry("a", "cat1", CapabilityStatus.IMPLEMENTED),
            CapabilityEntry("b", "cat1", CapabilityStatus.PLANNED),
            CapabilityEntry("c", "cat2", CapabilityStatus.STUB),
            CapabilityEntry("d", "cat2", CapabilityStatus.IMPLEMENTED),
        ]
    )


def test_catalog_by_status_filters_implemented():
    """by_status() returns only entries with the requested status."""
    catalog = _make_catalog()
    implemented = catalog.by_status(CapabilityStatus.IMPLEMENTED)
    assert len(implemented) == 2
    assert all(e.status == CapabilityStatus.IMPLEMENTED for e in implemented)


def test_catalog_by_status_filters_planned():
    """by_status() with PLANNED returns only planned entries."""
    catalog = _make_catalog()
    planned = catalog.by_status(CapabilityStatus.PLANNED)
    assert len(planned) == 1
    assert planned[0].name == "b"


def test_catalog_coverage_ratio():
    """coverage_ratio() = implemented / total."""
    catalog = _make_catalog()
    # 2 implemented out of 4
    assert catalog.coverage_ratio() == pytest.approx(0.5)


def test_catalog_coverage_ratio_empty():
    """coverage_ratio() returns 0.0 for empty catalog."""
    assert CapabilityCatalog().coverage_ratio() == 0.0


def test_catalog_by_category_groups_correctly():
    """by_category() returns only entries in the requested category."""
    catalog = _make_catalog()
    cat1 = catalog.by_category("cat1")
    assert len(cat1) == 2
    assert all(e.category == "cat1" for e in cat1)


# ---------------------------------------------------------------------------
# load_catalog / save_catalog
# ---------------------------------------------------------------------------


def test_load_catalog_loads_seed_file():
    """load_catalog() with no path loads the contracts/parity_catalog.yaml seed."""
    catalog = load_catalog()
    assert len(catalog.entries) > 0


def test_load_catalog_missing_path_returns_empty():
    """load_catalog() with a non-existent path returns an empty catalog."""
    catalog = load_catalog(Path("/nonexistent/path/parity_catalog.yaml"))
    assert catalog.entries == []


def test_save_load_catalog_roundtrip(tmp_path):
    """save_catalog() + load_catalog() preserve all entries."""
    original = _make_catalog()
    target = tmp_path / "catalog.yaml"
    save_catalog(original, target)
    restored = load_catalog(target)
    assert len(restored.entries) == len(original.entries)
    orig_names = {e.name for e in original.entries}
    rest_names = {e.name for e in restored.entries}
    assert orig_names == rest_names


# ---------------------------------------------------------------------------
# run_parity_audit / ParityReport
# ---------------------------------------------------------------------------


def test_run_parity_audit_returns_parity_report():
    """run_parity_audit() returns a ParityReport."""
    report = run_parity_audit()
    assert isinstance(report, ParityReport)


def test_run_parity_audit_total_positive():
    """ParityReport.total is greater than 0 (seed catalog has entries)."""
    report = run_parity_audit()
    assert report.total > 0


def test_run_parity_audit_coverage_ratio_positive():
    """ParityReport.coverage_ratio is > 0 (some entries are implemented)."""
    report = run_parity_audit()
    assert report.coverage_ratio > 0.0


def test_parity_report_to_dict_serialisable():
    """ParityReport.to_dict() produces a JSON-serialisable dict."""
    report = run_parity_audit()
    d = report.to_dict()
    assert json.dumps(d)  # must not raise
    assert "total" in d
    assert "coverage_ratio" in d
