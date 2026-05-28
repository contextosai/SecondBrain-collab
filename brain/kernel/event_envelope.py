"""Envelope wrapping every persisted run item with provenance metadata.

The session log doubles as the system's source of truth — every state
change is a typed item, and every item carries one extra layer of
metadata per record:

* **seq** — monotonic, per-session, gap-free; the address you replay
  from, fork from, and resume after.
* **ts** — ISO-8601 UTC, so log slices line up with external observers.
* **run_id** / **trace_id** / **parent_span_id** — links into the
  observability backplane: every persisted item can be correlated to
  the run that produced it and the span it was nested inside.
* **source** — closed enum of legitimate writers
  (``runner``, ``compaction``, ``hook``, ``handoff``, ``approval``,
  ``recovery``, ``fork``, ``import``). Unknown sources are rejected
  rather than silently accepted — a typo here makes audits lie.

The envelope is intentionally *separate* from the item it wraps:

* :class:`EventEnvelope` is the bookkeeping metadata. Frozen, hashable,
  pure value type.
* :class:`EnvelopedItem` pairs an envelope with a
  :class:`brain.kernel.items.RunItem`. The envelope owner (the session)
  assigns ``seq``; this module just records what it was told.

``seq`` assignment lives in the session, not here. We deliberately
keep this module free of mutable state so it stays trivially testable
and reusable across InMemorySession, SQLiteSession, and any future
backend.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, get_args

from brain.kernel.items import RunItem

__all__ = [
    "VALID_SOURCES",
    "EnvelopeSource",
    "EnvelopedItem",
    "EventEnvelope",
    "envelope_from_dict",
    "envelope_to_dict",
    "make_envelope",
]


# Closed enum of legitimate envelope sources. Add a new value here
# only when a real new writer appears — typos are the failure mode this
# closed set protects against.
EnvelopeSource = Literal[
    "runner",
    "compaction",
    "hook",
    "handoff",
    "approval",
    "recovery",
    "fork",
    "import",
]


VALID_SOURCES: frozenset[str] = frozenset(get_args(EnvelopeSource))


def _now_iso() -> str:
    """ISO-8601 UTC timestamp. Single source so tests can monkey-patch it."""
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """Provenance metadata for one persisted run item.

    Frozen so it's hashable + safe to share between threads. Assigned
    once by the session at write time; never mutated.

    ``seq`` is monotonic *within a single session*. Two different
    sessions own independent seq spaces. Gaps are not produced by the
    session itself (every persisted item gets the next seq); a gap on
    read therefore means data loss.
    """

    seq: int
    ts: str  # ISO-8601 UTC
    run_id: str
    source: EnvelopeSource
    trace_id: str | None = None
    parent_span_id: str | None = None

    def __post_init__(self) -> None:
        # ``object.__setattr__`` is needed because the dataclass is frozen,
        # but we still want fast invariant checks at construction time.
        if self.seq < 0:
            raise ValueError(f"envelope seq must be >= 0, got {self.seq}")
        if not isinstance(self.ts, str) or not self.ts:
            raise ValueError("envelope ts must be a non-empty ISO-8601 string")
        if self.source not in VALID_SOURCES:
            raise ValueError(
                f"envelope source must be one of {sorted(VALID_SOURCES)}, got {self.source!r}"
            )


@dataclass(slots=True)
class EnvelopedItem:
    """An :class:`EventEnvelope` paired with the item it wraps."""

    envelope: EventEnvelope
    item: RunItem


def make_envelope(
    *,
    seq: int,
    run_id: str,
    source: str,
    trace_id: str | None = None,
    parent_span_id: str | None = None,
    ts: str | None = None,
) -> EventEnvelope:
    """Construct an :class:`EventEnvelope` with the current UTC timestamp.

    ``ts`` defaults to ``datetime.now(timezone.utc).isoformat()`` —
    pass it explicitly only if you need to record a non-wall-clock
    instant (e.g. when replaying a recovered exec). ``source`` is
    validated against :data:`VALID_SOURCES` via the dataclass post-init
    so typos raise immediately.
    """

    if ts is None:
        ts = _now_iso()
    # Cast the runtime string to the Literal type; __post_init__ enforces
    # the validity check.
    return EventEnvelope(
        seq=int(seq),
        ts=ts,
        run_id=run_id,
        source=source,  # type: ignore[arg-type]
        trace_id=trace_id,
        parent_span_id=parent_span_id,
    )


def envelope_to_dict(env: EventEnvelope) -> dict[str, Any]:
    """Serialise an envelope to a plain dict suitable for JSON encoding.

    ``None``-valued optional fields are still emitted so a decoder can
    distinguish "absent" from "missing": the column is always present.
    """
    return {
        "seq": env.seq,
        "ts": env.ts,
        "run_id": env.run_id,
        "source": env.source,
        "trace_id": env.trace_id,
        "parent_span_id": env.parent_span_id,
    }


def envelope_from_dict(data: dict[str, Any]) -> EventEnvelope:
    """Reconstruct an envelope from its dict form.

    Unknown keys are ignored (forward-compat with envelopes written by
    newer kernels). Missing required keys raise :class:`KeyError`
    immediately — we'd rather fail loud on corruption than degrade.
    """
    return EventEnvelope(
        seq=int(data["seq"]),
        ts=str(data["ts"]),
        run_id=str(data["run_id"]),
        source=data["source"],
        trace_id=data.get("trace_id"),
        parent_span_id=data.get("parent_span_id"),
    )
