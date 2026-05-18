"""Friction detector — scans for accumulating problems.

The friction scan is the complement of ``sb doctor``: doctor verifies
that the system is configured and reachable; friction surfaces "things
that are quietly piling up" — stale tasks, old open loops, unanswered
decisions, archived results that never landed, heartbeat staleness.

Each check is a small, side-effect-free probe returning a
``FrictionFinding``. Severity tiers (``info`` / ``warning`` / ``high``)
let callers (CLI, future proactive loop, dashboard) filter.

This file imports the dataclasses + the registered probes; ``scan()``
is the entry point.
"""

from .types import FrictionFinding, FrictionReport, Severity
from .detector import (
    FrictionScanner,
    available_probes,
    scan,
)

__all__ = [
    "FrictionFinding",
    "FrictionReport",
    "Severity",
    "FrictionScanner",
    "available_probes",
    "scan",
]
