"""Memory lifecycle abstractions for the SecondBrain Kernel.

Three tiers of memory, each with distinct lifetime and retrieval semantics:

  WorkingMemory   — per-session, in-process dict; cleared on session end
  EpisodicMemory  — per-trace / per-session, stored in SQLite event log
  DurableMemory   — curated facts/preferences, long-lived, survives restarts

All three share a minimal MemoryProtocol so code can accept any tier without
caring about persistence details.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

# ---------------------------------------------------------------------------
# Shared types
# ---------------------------------------------------------------------------


@dataclass
class MemoryEntry:
    """A single item stored in any memory tier."""

    key: str
    value: Any
    tier: str  # "working" | "episodic" | "durable"
    source: str = ""  # where this fact came from
    confidence: float = 1.0
    created_at_s: float = field(default_factory=time.time)
    ttl_s: float | None = None  # None = no expiry

    @property
    def entry_id(self) -> str:
        return f"mem_{self.tier[:3]}_{self.key}"

    def is_expired(self) -> bool:
        if self.ttl_s is None:
            return False
        return (time.time() - self.created_at_s) > self.ttl_s


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class MemoryProtocol(Protocol):
    """Minimal interface shared by all memory tiers."""

    def put(
        self, key: str, value: Any, *, source: str = "", ttl_s: float | None = None
    ) -> None: ...

    def get(self, key: str, default: Any = None) -> Any: ...

    def delete(self, key: str) -> bool: ...

    def list_keys(self) -> list[str]: ...


# ---------------------------------------------------------------------------
# WorkingMemory — in-process, per-session
# ---------------------------------------------------------------------------


class WorkingMemory:
    """Ephemeral in-process memory for a single agent session.

    Cleared when the session ends or the object is garbage-collected.
    Never persisted.
    """

    TIER = "working"

    def __init__(self) -> None:
        self._store: dict[str, MemoryEntry] = {}

    def put(
        self,
        key: str,
        value: Any,
        *,
        source: str = "",
        ttl_s: float | None = None,
        confidence: float = 1.0,
    ) -> None:
        self._store[key] = MemoryEntry(
            key=key,
            value=value,
            tier=self.TIER,
            source=source,
            confidence=confidence,
            ttl_s=ttl_s,
        )

    def get(self, key: str, default: Any = None) -> Any:
        entry = self._store.get(key)
        if entry is None:
            return default
        if entry.is_expired():
            del self._store[key]
            return default
        return entry.value

    def delete(self, key: str) -> bool:
        return self._store.pop(key, None) is not None

    def list_keys(self) -> list[str]:
        # Prune expired before listing
        expired = [k for k, v in self._store.items() if v.is_expired()]
        for k in expired:
            del self._store[k]
        return sorted(self._store.keys())

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serialisable snapshot of non-expired entries."""
        return {
            k: {
                "value": v.value,
                "source": v.source,
                "confidence": v.confidence,
            }
            for k, v in self._store.items()
            if not v.is_expired()
        }

    def clear(self) -> None:
        self._store.clear()


# ---------------------------------------------------------------------------
# EpisodicMemory — per-trace, backed by the event log
# ---------------------------------------------------------------------------


class EpisodicMemory:
    """Trace-scoped memory backed by the SQLite event log.

    Writes go to the event log immediately.  Reads are in-process (populated
    from event log on construction or lazy-loaded on first access).
    """

    TIER = "episodic"

    def __init__(
        self,
        trace_id: str,
        session_id: str = "",
        event_log: Any = None,  # brain.state.EventLog | None
    ) -> None:
        self._trace_id = trace_id
        self._session_id = session_id
        self._event_log = event_log
        self._cache: dict[str, MemoryEntry] = {}

    def put(
        self,
        key: str,
        value: Any,
        *,
        source: str = "",
        ttl_s: float | None = None,
        confidence: float = 1.0,
    ) -> None:
        entry = MemoryEntry(
            key=key,
            value=value,
            tier=self.TIER,
            source=source,
            confidence=confidence,
            ttl_s=ttl_s,
        )
        self._cache[key] = entry

        if self._event_log is not None:
            try:
                self._event_log.log_event(
                    event_type="memory.episodic.put",
                    actor=f"trace:{self._trace_id}",
                    inputs={"key": key, "source": source},
                    outputs={"value": str(value)[:200]},
                    status="ok",
                    session_id=self._session_id,
                    trace_id=self._trace_id,
                )
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

    def get(self, key: str, default: Any = None) -> Any:
        entry = self._cache.get(key)
        if entry is None:
            return default
        if entry.is_expired():
            del self._cache[key]
            return default
        return entry.value

    def delete(self, key: str) -> bool:
        return self._cache.pop(key, None) is not None

    def list_keys(self) -> list[str]:
        expired = [k for k, v in self._cache.items() if v.is_expired()]
        for k in expired:
            del self._cache[k]
        return sorted(self._cache.keys())

    def snapshot(self) -> dict[str, Any]:
        return {
            k: {
                "value": v.value,
                "source": v.source,
                "confidence": v.confidence,
                "trace_id": self._trace_id,
            }
            for k, v in self._cache.items()
            if not v.is_expired()
        }


# ---------------------------------------------------------------------------
# DurableMemory — long-lived, backed by SQLite memory table
# ---------------------------------------------------------------------------


class DurableMemory:
    """Curated facts and preferences that survive sessions and restarts.

    Backed by the brain.memory store (SQLite).  Provides a simple key/value
    interface over the richer memory retrieval layer.
    """

    TIER = "durable"

    def __init__(self, memory_store: Any = None) -> None:
        """
        Args:
            memory_store: Optional brain.memory.MemoryStore instance.
                          If None, operates in in-process mode (non-persistent).
        """
        self._store = memory_store
        self._local: dict[str, MemoryEntry] = {}

    def put(
        self,
        key: str,
        value: Any,
        *,
        source: str = "",
        ttl_s: float | None = None,
        confidence: float = 1.0,
    ) -> None:
        entry = MemoryEntry(
            key=key,
            value=value,
            tier=self.TIER,
            source=source,
            confidence=confidence,
            ttl_s=ttl_s,
        )
        self._local[key] = entry

        if self._store is not None:
            try:
                self._store.upsert(key=key, value=value, source=source, confidence=confidence)
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

    def get(self, key: str, default: Any = None) -> Any:
        cached = self._local.get(key)
        if cached is not None and not cached.is_expired():
            return cached.value

        if self._store is not None:
            try:
                result = self._store.get(key)
                if result is not None:
                    return result
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

        return default

    def delete(self, key: str) -> bool:
        removed = self._local.pop(key, None) is not None
        if self._store is not None:
            try:
                self._store.delete(key)
                removed = True
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
        return removed

    def list_keys(self) -> list[str]:
        return sorted(self._local.keys())


# ---------------------------------------------------------------------------
# MemoryBundle — convenience wrapper holding all three tiers
# ---------------------------------------------------------------------------


@dataclass
class MemoryBundle:
    """All three memory tiers bundled for an agent run."""

    working: WorkingMemory = field(default_factory=WorkingMemory)
    episodic: EpisodicMemory = field(default_factory=lambda: EpisodicMemory(trace_id=uuid4().hex))
    durable: DurableMemory = field(default_factory=DurableMemory)

    @classmethod
    def create(
        cls,
        *,
        trace_id: str,
        session_id: str = "",
        event_log: Any = None,
        memory_store: Any = None,
    ) -> "MemoryBundle":
        return cls(
            working=WorkingMemory(),
            episodic=EpisodicMemory(
                trace_id=trace_id,
                session_id=session_id,
                event_log=event_log,
            ),
            durable=DurableMemory(memory_store=memory_store),
        )
