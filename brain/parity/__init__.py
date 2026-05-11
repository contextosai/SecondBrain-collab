"""Parity audit framework — capability catalog and coverage reporting."""

from __future__ import annotations

from .audit import ParityReport, run_parity_audit
from .catalog import (
    CapabilityCatalog,
    CapabilityEntry,
    CapabilityStatus,
    load_catalog,
    save_catalog,
)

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
