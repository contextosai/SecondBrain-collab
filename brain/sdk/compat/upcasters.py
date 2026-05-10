"""Pure-function snapshot upcasters.

Each upcaster is a ``(dict) -> dict`` function that transforms a snapshot
from one schema version to the next. They must be pure (no side effects) and
must update ``meta.schema_version`` in the output.

The ``UPCASTERS`` registry maps ``(from_version, to_version)`` to the
appropriate function.  Multi-hop chains (v1 -> v2 -> v3) are composed
automatically by ``SchemaVersionRegistry.upcast()``.
"""

from __future__ import annotations

from typing import Callable

# ---------------------------------------------------------------------------
# Individual upcasters (one per (from, to) step)
# ---------------------------------------------------------------------------

# Placeholder example: v1 -> v1.1 (not yet released).
# Uncomment and adapt when v1.1 is introduced.
#
# def upcast_v1_to_v1_1(snapshot: dict) -> dict:
#     """v1.1 adds an explicit ``derived_signals`` section if absent."""
#     out = {**snapshot}
#     out["payload"] = {**snapshot.get("payload", {})}
#     out["payload"].setdefault("derived_signals", {})
#     out["meta"] = {**snapshot.get("meta", {})}
#     out["meta"]["schema_version"] = "v1.1"
#     return out

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def upcast_v1_to_v2(snapshot: dict) -> dict:
    """v2 adds an optional cognitive snapshot section."""

    out = {**snapshot}
    out["payload"] = {**snapshot.get("payload", {})}
    out["payload"].setdefault("cognitive", None)
    out["meta"] = {**snapshot.get("meta", {})}
    out["meta"]["schema_version"] = "v2"
    return out


UPCASTERS: dict[tuple[str, str], Callable[[dict], dict]] = {
    ("v1", "v2"): upcast_v1_to_v2,
}
