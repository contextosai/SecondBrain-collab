"""Parity audit framework — capability catalog and coverage reporting."""

from __future__ import annotations

from .catalog import (
    CapabilityEntry,
    CapabilityStatus,
    CapabilityCatalog,
    load_catalog,
    save_catalog,
)
from .audit import ParityReport, run_parity_audit

__all__ = [
    # catalog
    "CapabilityEntry",
    "CapabilityStatus",
    "CapabilityCatalog",
    "load_catalog",
    "save_catalog",
    # audit
    "ParityReport",
    "run_parity_audit",
]
