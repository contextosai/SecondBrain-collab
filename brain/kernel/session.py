"""Lightweight conversation-session abstraction for the kernel.

A *session* persists the ordered list of messages exchanged with an
agent so subsequent runs can resume context without the caller having
to manage a separate history list. The contract is intentionally
minimal — four async methods — so anything from an in-memory dict to a
SQLite file to a remote durable store can satisfy it.

* :class:`SessionProtocol` — runtime-checkable Protocol; what most code
  should depend on.
* :class:`SessionBase` — ABC for first-party implementations; gives you
  ``session_id`` storage and a default ``__repr__``.
* :class:`InMemorySession` — dict-backed, ideal for tests.
* :class:`SQLiteSession` — single-file durable store, suitable for the
  CLI and local daemons.

A *message* is any JSON-serialisable mapping that contains at least a
``"role"``. The session does not interpret content; it just stores and
returns it in insertion order.

The optional ``limit`` argument to :meth:`get_items` returns the *most
recent* N items in chronological order, which is what context-window
trimming wants.

Seq-addressed extensions
========================

In addition to the minimal Protocol surface, the first-party
:class:`InMemorySession` and :class:`SQLiteSession` implementations also
support stable, monotonic per-session sequence numbers:

* :meth:`get_items_with_seq` — same items, paired with their seq.
* :meth:`replay_after` — items strictly after a known seq. Raises if
  that seq isn't actually in the session, because silently degrading to
  "replay everything" on a typo hides bugs.
* :meth:`fork` — branch the session at a checkpoint into a new
  ``session_id``. Validates the seq exists; rejects pre-existing
  destinations.

These are concrete methods on the first-party classes (not in the
Protocol) so external session implementations don't have to change. A
SQLite database written before this retrofit gets the ``seq`` column
added and backfilled on first open.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import asdict, fields, is_dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from brain.kernel.event_envelope import (
    EnvelopedItem,
    EventEnvelope,
    envelope_from_dict,
    envelope_to_dict,
    make_envelope,
)
from brain.kernel.item_applier import ItemApplierRegistry, replay_to_state
from brain.kernel.sqlite_resilience import open_sqlite_with_wal_fallback
from brain.kernel.items import (
    AgentMetadataItem,
    ApprovalDecisionItem,
    ApprovalRequestItem,
    CompactionItem,
    ErrorItem,
    ForkItem,
    GuardrailItem,
    HandoffItem,
    MessageItem,
    ReasoningItem,
    RunItem,
    SubagentStartItem,
    SubagentStopItem,
    ToolCallItem,
    ToolOutputItem,
    TurnContextItem,
    UserMessageItem,
)

__all__ = [
    "InMemorySession",
    "SQLiteSession",
    "SessionBase",
    "SessionForkError",
    "SessionProtocol",
    "item_from_dict",
    "item_to_dict",
]


# ---------------------------------------------------------------------------
# RunItem serialisation helpers (kept local to the session module — the
# items module stays free of persistence concerns).
# ---------------------------------------------------------------------------


# Closed dispatch table: kind → dataclass. New item kinds added to
# items.py must be added here too, or persistence silently drops them.
# We deliberately keep this as a single source of truth rather than a
# subclass-walking ``__subclasses__`` loop — explicit beats clever
# when round-trips touch durable state.
_KIND_TO_CLS: dict[str, type[RunItem]] = {
    "user_message": UserMessageItem,
    "message": MessageItem,
    "tool_call": ToolCallItem,
    "tool_output": ToolOutputItem,
    "handoff": HandoffItem,
    "reasoning": ReasoningItem,
    "guardrail": GuardrailItem,
    "turn_context": TurnContextItem,
    "agent_metadata": AgentMetadataItem,
    "approval_request": ApprovalRequestItem,
    "approval_decision": ApprovalDecisionItem,
    "compaction": CompactionItem,
    "fork": ForkItem,
    "error": ErrorItem,
    "subagent_start": SubagentStartItem,
    "subagent_stop": SubagentStopItem,
}


def item_to_dict(item: RunItem) -> dict[str, Any]:
    """Serialise a :class:`RunItem` to a plain dict.

    Uses :func:`dataclasses.asdict` to handle every defaulted /
    optional field uniformly. The ``kind`` discriminator survives the
    round-trip so the inverse can dispatch.
    """
    if not is_dataclass(item):
        raise TypeError(f"item must be a RunItem dataclass, got {type(item).__name__}")
    return asdict(item)


def item_from_dict(data: Mapping[str, Any]) -> RunItem:
    """Inverse of :func:`item_to_dict`.

    Raises :class:`ValueError` on unknown ``kind`` or missing fields —
    we'd rather fail loud on a corrupt row than silently drop data.
    """
    kind = data.get("kind")
    if not kind or kind not in _KIND_TO_CLS:
        raise ValueError(f"unknown or missing item kind: {kind!r}")
    cls = _KIND_TO_CLS[kind]
    # Strip unknown keys for forward-compat: a newer kernel may have
    # added fields that this reader doesn't know about yet.
    known = {f.name for f in fields(cls)}
    kwargs = {k: v for k, v in data.items() if k in known}
    # ``tuple`` fields (e.g. CompactionItem.original_range) survive
    # JSON as lists; coerce back to a tuple so equality holds.
    if cls is CompactionItem and isinstance(kwargs.get("original_range"), list):
        kwargs["original_range"] = tuple(kwargs["original_range"])  # type: ignore[assignment]
    return cls(**kwargs)


def _item_dict_to_session_payload(item_dict: dict[str, Any]) -> dict[str, Any]:
    """Wrap a serialised :class:`RunItem` so it satisfies the legacy
    ``role`` invariant of the session payload column.

    The session has always required ``"role"`` on every item. To keep
    that invariant intact under enveloped writes we synthesise a
    deterministic role from the item kind (``role = "kind:<kind>"``)
    so legacy readers don't choke. The full item dict lives under
    ``"_item"`` for the enveloped reader to reconstitute.
    """
    return {
        "role": f"kind:{item_dict['kind']}",
        "_item": item_dict,
    }


def _julianday_to_iso(julian: float | int | str | None) -> str:
    """Convert SQLite's ``julianday('now')`` value to an ISO-8601 UTC string.

    Used when synthesising a recovery envelope for a legacy row that
    has no persisted envelope: we'd rather surface the row's
    persisted ``created_at`` than ``datetime.now()`` (which would
    mislead an auditor about when the row was actually written).
    """
    if julian is None:
        return make_envelope(seq=0, run_id="legacy", source="recovery").ts
    try:
        # Julian day 2440587.5 = 1970-01-01T00:00:00Z; one day = 86400s.
        from datetime import datetime, timezone

        unix_ts = (float(julian) - 2440587.5) * 86400.0
        return datetime.fromtimestamp(unix_ts, tz=timezone.utc).isoformat()
    except (ValueError, TypeError):  # silent-ok: fall back to now()
        return make_envelope(seq=0, run_id="legacy", source="recovery").ts


def _is_typed_item_payload(payload: Mapping[str, Any]) -> bool:
    """True iff the row was written via the envelope-aware path.

    Used by legacy ``get_items``/``get_items_with_seq``/``replay_after``
    to hide typed-bookkeeping rows from callers that expect the
    pre-retrofit plain-dict view. Detection is by the synthetic
    ``role`` prefix the envelope writer adds — see
    :func:`_item_dict_to_session_payload`.
    """
    role = payload.get("role")
    return isinstance(role, str) and role.startswith("kind:")


def _payload_to_item(payload: Mapping[str, Any]) -> RunItem | None:
    """Reconstruct a :class:`RunItem` from a session payload.

    Returns ``None`` if the payload looks like a *legacy* row (one
    written via :meth:`add_items` with a plain dict that has nothing
    to do with the typed taxonomy). Callers synthesise a placeholder
    item in that case — see :meth:`SQLiteSession.get_enveloped`.
    """
    inner = payload.get("_item")
    if not isinstance(inner, Mapping):
        return None
    try:
        return item_from_dict(inner)
    except (ValueError, TypeError):
        return None


SessionItem = Mapping[str, Any]


class SessionForkError(RuntimeError):
    """Raised when a fork/replay operation cannot be completed safely.

    Single error type for everything that touches seq-addressed
    operations — replay-with-unknown-seq, fork-with-unknown-seq,
    fork-to-existing-destination. The message string carries the detail;
    we deliberately don't split into a hierarchy because every caller
    handles all three identically (surface the message, bail).
    """


@runtime_checkable
class SessionProtocol(Protocol):
    """The minimal interface a session must implement.

    The four legacy methods (``get_items`` / ``add_items`` /
    ``pop_item`` / ``clear_session``) are unchanged. The new
    envelope-aware methods (``add_enveloped`` / ``get_enveloped`` /
    ``derived_state``) are *additive* — third-party implementations
    don't have to provide them, but the first-party
    :class:`InMemorySession` and :class:`SQLiteSession` do.
    """

    session_id: str

    async def get_items(self, limit: int | None = None) -> list[SessionItem]: ...

    async def add_items(self, items: list[SessionItem]) -> None: ...

    async def pop_item(self) -> SessionItem | None: ...

    async def clear_session(self) -> None: ...


class SessionBase(ABC):
    """ABC for in-tree session implementations."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id

    @abstractmethod
    async def get_items(self, limit: int | None = None) -> list[SessionItem]: ...

    @abstractmethod
    async def add_items(self, items: list[SessionItem]) -> None: ...

    @abstractmethod
    async def pop_item(self) -> SessionItem | None: ...

    @abstractmethod
    async def clear_session(self) -> None: ...

    # ---- envelope-aware extensions (concrete subclasses override) -------

    async def add_enveloped(self, items: list[EnvelopedItem]) -> None:
        """Append a list of :class:`EnvelopedItem`s atomically."""
        raise NotImplementedError

    async def get_enveloped(
        self, limit: int | None = None, after_seq: int | None = None
    ) -> list[EnvelopedItem]:
        """Return enveloped items, optionally limited / sliced by seq."""
        raise NotImplementedError

    async def derived_state(
        self, registry: ItemApplierRegistry, *, initial: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Replay the canonical stream through ``registry`` and return state."""
        enveloped = await self.get_enveloped()
        return replay_to_state(
            ((env_item.envelope, env_item.item) for env_item in enveloped),
            registry,
            initial=initial,
        )

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"{type(self).__name__}(session_id={self.session_id!r})"


# ---------------------------------------------------------------------------
# In-memory implementation
# ---------------------------------------------------------------------------


class InMemorySession(SessionBase):
    """Dict-backed session; not durable, safe for tests.

    State is per-instance — two ``InMemorySession("sess-1")`` constructed
    in the same process do NOT share items, matching pre-retrofit
    behaviour that existing tests rely on.

    Fork still has to deliver items to a destination ``session_id`` that
    a different consumer can open. We do that through a class-level
    *fork-seed registry*: :meth:`fork` writes the forked items to
    ``InMemorySession._fork_seeds[dest_id]``, and a freshly-constructed
    ``InMemorySession(dest_id)`` picks them up exactly once. The seed is
    popped on first read, so a second open of the same destination
    starts empty (the seed has already been consumed). For durable
    cross-instance forks, use :class:`SQLiteSession`.
    """

    # Class-level "post-fork delivery" mailbox. Keyed by the destination
    # session_id. Cleared once a constructor consumes the seed. Each
    # entry is ``(seq, payload_dict, optional_envelope)`` — the
    # envelope is preserved so the child session can surface the right
    # provenance (``source="fork"`` on the ForkItem header,
    # ``source="recovery"`` on legacy rows that had no envelope).
    _fork_seeds: dict[str, list[tuple[int, dict[str, Any], EventEnvelope | None]]] = {}
    _fork_seeds_lock = threading.Lock()

    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)
        # ``_items`` keeps the pre-retrofit ``list[dict]`` shape so
        # callers that side-load raw items via the private attribute
        # (e.g. tests exercising defensive-parse paths) keep working.
        # ``_seqs`` is the parallel seq column; ``_next_seq`` is the
        # monotonic counter (never reset by ``clear_session``, so forks
        # and replays don't reuse retired seqs in surprising ways
        # within a single session lifetime).
        # ``_envelopes`` is a parallel list of optional envelopes — one
        # per item, ``None`` when the row was written via legacy
        # ``add_items`` *and* didn't go through the envelope synth path
        # (the latter happens only for pre-retrofit seeds and for the
        # explicit side-load fixture used by some tests).
        self._items: list[dict[str, Any]] = []
        self._seqs: list[int] = []
        self._envelopes: list[EventEnvelope | None] = []
        self._next_seq: int = 1
        with InMemorySession._fork_seeds_lock:
            seed = InMemorySession._fork_seeds.pop(session_id, None)
        if seed:
            for seq, it, env in seed:
                self._items.append(dict(it))
                self._seqs.append(seq)
                self._envelopes.append(env)
            self._next_seq = self._seqs[-1] + 1
        self._lock = asyncio.Lock()

    def _seq_for(self, index: int) -> int | None:
        """Return the recorded seq for the item at ``_items[index]``.

        Returns ``None`` if no seq was recorded (which happens only when
        a caller side-loads ``_items`` directly). Used by the seq-aware
        accessors to skip those side-loaded rows.
        """
        return self._seqs[index] if index < len(self._seqs) else None

    async def get_items(self, limit: int | None = None) -> list[SessionItem]:
        async with self._lock:
            # Skip typed-bookkeeping rows (role prefixed with "kind:") —
            # these are the new envelope-aware rows that legacy callers
            # have no contract for. They surface only through
            # :meth:`get_enveloped`.
            visible = [it for it in self._items if not _is_typed_item_payload(it)]
            if limit is None or limit >= len(visible):
                return list(visible)
            if limit <= 0:
                return []
            return list(visible[-limit:])

    async def add_items(self, items: list[SessionItem]) -> None:
        if not items:
            return
        async with self._lock:
            for item in items:
                if "role" not in item:
                    raise ValueError("session items must include a 'role' field")
                self._items.append(dict(item))
                self._seqs.append(self._next_seq)
                # Legacy plain-dict writes get no envelope. ``add_enveloped``
                # is the right path when callers want provenance metadata.
                self._envelopes.append(None)
                self._next_seq += 1

    async def pop_item(self) -> SessionItem | None:
        async with self._lock:
            if not self._items:
                return None
            item = self._items.pop()
            # Keep ``_seqs`` and ``_envelopes`` aligned with ``_items``;
            # if a side-loaded row landed past the tracked seqs, just
            # leave the seq bookkeeping alone.
            if len(self._seqs) > len(self._items):
                self._seqs.pop()
            if len(self._envelopes) > len(self._items):
                self._envelopes.pop()
            return item

    async def clear_session(self) -> None:
        async with self._lock:
            self._items.clear()
            self._seqs.clear()
            self._envelopes.clear()
            # ``_next_seq`` deliberately keeps climbing so a downstream
            # consumer that cached a higher seq doesn't see it reappear
            # against unrelated data after a clear.

    # -- seq-addressed extensions -----------------------------------------

    def _seq_pairs(self) -> list[tuple[int, dict[str, Any]]]:
        """Return ``[(seq, item)]`` for every legacy item that carries a seq.

        Side-loaded items without a recorded seq are silently dropped —
        the seq-addressed surface deals only in items that went through
        :meth:`add_items` (or a fork seed). This is intentional: a row
        without a seq has no stable address to refer to it by.

        Typed-bookkeeping rows (role prefixed with ``kind:``) are also
        skipped so legacy callers of :meth:`get_items_with_seq` and
        :meth:`replay_after` keep seeing only the plain-dict rows they
        used to see. Use :meth:`_all_seq_pairs` when you need to walk
        every row regardless of provenance (fork, derived_state, etc.).
        """
        return [
            (seq, payload)
            for seq, payload in self._all_seq_pairs()
            if not _is_typed_item_payload(payload)
        ]

    def _all_seq_pairs(self) -> list[tuple[int, dict[str, Any]]]:
        """Return ``[(seq, item)]`` for every item, typed or legacy."""
        return [
            (self._seqs[i], self._items[i]) for i in range(min(len(self._items), len(self._seqs)))
        ]

    async def get_items_with_seq(self, limit: int | None = None) -> list[tuple[int, SessionItem]]:
        """Return ``[(seq, item), ...]`` in insertion order."""
        async with self._lock:
            rows = self._seq_pairs()
            if limit is None or limit >= len(rows):
                return rows
            if limit <= 0:
                return []
            return rows[-limit:]

    async def replay_after(self, last_seq: int) -> list[tuple[int, SessionItem]]:
        """Return items strictly after ``last_seq``.

        Raises :class:`SessionForkError` if ``last_seq`` is non-zero and
        does not match any item — a typo silently degrading to "replay
        everything" would lose data.
        """
        if last_seq < 0:
            raise SessionForkError(f"invalid last_seq: {last_seq}")
        async with self._lock:
            rows = self._seq_pairs()
            if last_seq == 0:
                return rows
            if not any(seq == last_seq for seq, _ in rows):
                raise SessionForkError(
                    f"last_seq {last_seq} not found in session {self.session_id}"
                )
            return [(seq, it) for seq, it in rows if seq > last_seq]

    async def fork(self, dest_session_id: str, src_seq: int = 0) -> str:
        """Branch this session into ``dest_session_id`` at the checkpoint.

        ``src_seq=0`` forks the whole history; any positive value forks
        through that seq inclusive. The destination must not already
        have a pending fork-seed waiting — overwriting one silently
        would lose the prior fork.

        A :class:`ForkItem` is prepended to the destination as its
        first item (envelope ``source="fork"``) so a consumer reading
        the child can identify its origin without an out-of-band
        lookup. The legacy "src_seq used" anchor is preserved by
        copying the items at their original seqs after the fork
        marker.
        """
        if not dest_session_id:
            raise SessionForkError("dest_session_id is required")
        if dest_session_id == self.session_id:
            raise SessionForkError("src and dest must differ")
        if src_seq < 0:
            raise SessionForkError(f"invalid src_seq: {src_seq}")
        async with self._lock:
            rows = self._all_seq_pairs()
            if not rows:
                raise SessionForkError(f"source session {self.session_id} is empty")
            if src_seq > 0:
                cut = None
                for i, (seq, _) in enumerate(rows):
                    if seq == src_seq:
                        cut = i + 1
                        break
                if cut is None:
                    raise SessionForkError(
                        f"src_seq {src_seq} not found in session {self.session_id}"
                    )
                rows = rows[:cut]

            # Prepend a ForkItem at the lowest possible seq so it never
            # collides with an existing src seq. Seqs are stored as
            # ints; we use 0 as the fork-marker seq (legacy add_items
            # starts at 1, so 0 is always free).
            fork_at_seq = src_seq if src_seq > 0 else rows[-1][0]
            fork_item = ForkItem(
                agent_name="framework",
                forked_from_session_id=self.session_id,
                forked_at_seq=fork_at_seq,
            )
            fork_payload = _item_dict_to_session_payload(item_to_dict(fork_item))
            fork_env = make_envelope(seq=0, run_id="fork", source="fork")
            # Map source-row seqs to (payload, envelope) for the seed.
            # The source envelope is preserved when present so the
            # child's view shows the original provenance; otherwise we
            # leave it None and the reader synthesises a recovery
            # envelope on demand.
            row_envs: dict[int, EventEnvelope | None] = {
                self._seqs[i]: self._envelopes[i]
                for i in range(min(len(self._items), len(self._seqs), len(self._envelopes)))
            }
            seeded: list[tuple[int, dict[str, Any], EventEnvelope | None]] = [
                (0, fork_payload, fork_env)
            ]
            seeded.extend((seq, dict(it), row_envs.get(seq)) for seq, it in rows)

            with InMemorySession._fork_seeds_lock:
                if dest_session_id in InMemorySession._fork_seeds:
                    raise SessionForkError(f"destination session {dest_session_id} already exists")
                InMemorySession._fork_seeds[dest_session_id] = seeded
            return dest_session_id

    # -- enveloped extensions --------------------------------------------

    async def add_enveloped(self, items: list[EnvelopedItem]) -> None:
        """Append a list of :class:`EnvelopedItem`s atomically.

        Each envelope's ``seq`` is *the* seq stored — the caller owns
        seq assignment when going through this path. ``_next_seq`` is
        advanced past the maximum seq we just observed so future
        ``add_items`` calls do not clash.
        """
        if not items:
            return
        async with self._lock:
            for env_item in items:
                payload = _item_dict_to_session_payload(item_to_dict(env_item.item))
                self._items.append(payload)
                self._seqs.append(env_item.envelope.seq)
                self._envelopes.append(env_item.envelope)
            max_seq = max(env_item.envelope.seq for env_item in items)
            if max_seq >= self._next_seq:
                self._next_seq = max_seq + 1

    async def get_enveloped(
        self, limit: int | None = None, after_seq: int | None = None
    ) -> list[EnvelopedItem]:
        async with self._lock:
            n = min(len(self._items), len(self._seqs), len(self._envelopes))
            out: list[EnvelopedItem] = []
            for i in range(n):
                seq = self._seqs[i]
                if after_seq is not None and seq <= after_seq:
                    continue
                payload = self._items[i]
                item = _payload_to_item(payload)
                if item is None:
                    # Legacy plain-dict row — skip; the enveloped view
                    # surfaces only typed items. Callers who want the
                    # full row use :meth:`get_items`.
                    continue
                env = self._envelopes[i]
                if env is None:
                    env = make_envelope(seq=seq, run_id="legacy", source="recovery")
                out.append(EnvelopedItem(envelope=env, item=item))
            if limit is None or limit >= len(out):
                return out
            if limit <= 0:
                return []
            return out[-limit:]


# ---------------------------------------------------------------------------
# SQLite implementation
# ---------------------------------------------------------------------------


# Base DDL — creates the table and the original rowid-based index on
# fresh databases. The ``seq`` column is added by
# :meth:`SQLiteSession._migrate_schema` so a pre-retrofit database (no
# ``seq`` column) doesn't choke on a CREATE INDEX referencing a column
# that doesn't exist yet.
_DDL = """
CREATE TABLE IF NOT EXISTS session_items (
    rowid       INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT    NOT NULL,
    seq         INTEGER NOT NULL DEFAULT 0,
    payload     TEXT    NOT NULL,
    created_at  REAL    NOT NULL DEFAULT (julianday('now'))
);
CREATE INDEX IF NOT EXISTS idx_session_items_sid_rowid
    ON session_items(session_id, rowid);
"""


class SQLiteSession(SessionBase):
    """SQLite-backed session storing one row per item.

    Writes are wrapped in a per-instance lock so concurrent ``add_items``
    calls don't interleave INSERTs (SQLite serialises writes anyway, but
    the lock keeps row order predictable from Python's side).

    The seq-addressed extensions (:meth:`replay_after`, :meth:`fork`,
    :meth:`get_items_with_seq`) are implemented in terms of the
    per-session ``seq`` column. An existing pre-retrofit DB gets the
    column added and backfilled — see :meth:`_migrate_schema`.
    """

    def __init__(self, session_id: str, db_path: str | Path = ":memory:") -> None:
        super().__init__(session_id)
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        # Open through the resilience helper so WAL is enabled where it
        # works and we silently degrade to DELETE on network shares.
        # ``isolation_level=None`` keeps us in SQLite autocommit mode —
        # the pre-retrofit behaviour every call site below expects.
        open_result = open_sqlite_with_wal_fallback(
            self._db_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn = open_result.connection
        self._journal_mode = open_result.journal_mode
        # NORMAL+WAL is the standard durability/latency point for an
        # append log: fsync on checkpoint, not on every commit. On
        # in-memory and DELETE-mode databases this PRAGMA is benign.
        try:
            self._conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error:  # silent-ok: degraded sync mode is informational
            pass
        self._write_lock = threading.Lock()
        self._async_lock = asyncio.Lock()
        # Base DDL is safe on every shape (fresh DB, post-retrofit DB,
        # legacy pre-retrofit DB) because it only declares the table +
        # rowid index — both are IF NOT EXISTS, both predate the seq
        # column. The migration then handles the seq column and its
        # index in one place.
        self._conn.executescript(_DDL)
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        """One-shot migration for DBs created before later retrofits.

        Three failure modes we cover:

        1. Pre-seq DBs — the table lacks the ``seq`` column. Add it
           with a 0 default, then backfill from rowid order per
           session_id.
        2. Half-migrated seq column holds the zero default. Same
           backfill pass repairs it.
        3. Pre-envelope DBs — the table lacks the ``envelope`` JSON
           column. Add it with a NULL default; rows written by the
           legacy ``add_items`` path keep envelope IS NULL and the
           reader synthesises a ``recovery``-source envelope on demand.

        Idempotent: a second call is a no-op once everything is
        backfilled.
        """
        with self._write_lock:
            cols = {
                row[1] for row in self._conn.execute("PRAGMA table_info(session_items)").fetchall()
            }
            if "seq" not in cols:
                # SQLite's ALTER TABLE ADD COLUMN doesn't accept
                # `NOT NULL DEFAULT (expression)` cleanly across all
                # versions, so we add the column with a 0 default then
                # backfill explicitly below.
                self._conn.execute(
                    "ALTER TABLE session_items ADD COLUMN seq INTEGER NOT NULL DEFAULT 0"
                )
            if "envelope" not in cols:
                # Forward-only migration: nullable text column holding
                # serialised :class:`EventEnvelope` JSON. Legacy rows
                # keep NULL.
                self._conn.execute("ALTER TABLE session_items ADD COLUMN envelope TEXT")

            # Single source of truth for the seq-aware index lives in
            # the migration — running it on every open is cheap
            # (IF NOT EXISTS), and it stays close to the column it
            # depends on, so future schema changes don't drift apart.
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_session_items_sid_seq "
                "ON session_items(session_id, seq)"
            )

            # Backfill any rows where seq is still 0 — assign per-session
            # sequence numbers in rowid order. Uses a window function
            # available since SQLite 3.25 (2018).
            needs_backfill = self._conn.execute(
                "SELECT 1 FROM session_items WHERE seq = 0 LIMIT 1"
            ).fetchone()
            if needs_backfill is None:
                return
            self._conn.execute(
                """
                WITH ordered AS (
                    SELECT rowid AS rid,
                           ROW_NUMBER() OVER (
                               PARTITION BY session_id ORDER BY rowid
                           ) AS new_seq
                    FROM session_items
                )
                UPDATE session_items
                SET seq = (SELECT new_seq FROM ordered WHERE rid = session_items.rowid)
                WHERE seq = 0
                """
            )

    async def get_items(self, limit: int | None = None) -> list[SessionItem]:
        def _read() -> list[SessionItem]:
            # Read all rows in order and post-filter typed-bookkeeping
            # rows out of the legacy view. Doing the filter in Python
            # keeps the SQL portable across pre/post-retrofit schemas.
            rows = self._conn.execute(
                "SELECT payload FROM session_items WHERE session_id = ? ORDER BY rowid ASC",
                (self.session_id,),
            ).fetchall()
            items = [
                payload
                for payload in (json.loads(p) for (p,) in rows)
                if not _is_typed_item_payload(payload)
            ]
            if limit is None or limit >= len(items):
                return items
            if limit <= 0:
                return []
            return items[-limit:]

        return await asyncio.to_thread(_read)

    async def add_items(self, items: list[SessionItem]) -> None:
        if not items:
            return
        # Validate up front so we don't half-write on a bad item.
        for item in items:
            if "role" not in item:
                raise ValueError("session items must include a 'role' field")
        payloads = [json.dumps(dict(item), ensure_ascii=False) for item in items]

        def _write() -> None:
            with self._write_lock:
                row = self._conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM session_items WHERE session_id = ?",
                    (self.session_id,),
                ).fetchone()
                next_seq = int(row[0]) + 1
                # Legacy plain-dict writes get NULL envelope; the reader
                # synthesises a recovery-source envelope on demand.
                rows = [
                    (self.session_id, next_seq + i, payload, None)
                    for i, payload in enumerate(payloads)
                ]
                self._conn.executemany(
                    "INSERT INTO session_items(session_id, seq, payload, envelope) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )

        async with self._async_lock:
            await asyncio.to_thread(_write)

    async def pop_item(self) -> SessionItem | None:
        def _pop() -> SessionItem | None:
            with self._write_lock:
                row = self._conn.execute(
                    "SELECT rowid, payload FROM session_items "
                    "WHERE session_id = ? ORDER BY rowid DESC LIMIT 1",
                    (self.session_id,),
                ).fetchone()
                if row is None:
                    return None
                rowid, payload = row
                self._conn.execute("DELETE FROM session_items WHERE rowid = ?", (rowid,))
                return json.loads(payload)

        return await asyncio.to_thread(_pop)

    async def clear_session(self) -> None:
        def _clear() -> None:
            with self._write_lock:
                self._conn.execute(
                    "DELETE FROM session_items WHERE session_id = ?", (self.session_id,)
                )

        await asyncio.to_thread(_clear)

    # -- seq-addressed extensions -----------------------------------------

    async def get_items_with_seq(self, limit: int | None = None) -> list[tuple[int, SessionItem]]:
        """Return ``[(seq, item), ...]`` in insertion order.

        Typed-bookkeeping rows (role prefixed with ``kind:``) are
        skipped — this surface is the legacy seq view; the typed
        equivalent is :meth:`get_enveloped`.
        """

        def _read() -> list[tuple[int, SessionItem]]:
            rows = self._conn.execute(
                "SELECT seq, payload FROM session_items WHERE session_id = ? ORDER BY rowid ASC",
                (self.session_id,),
            ).fetchall()
            pairs = [
                (int(seq), payload)
                for seq, payload in ((seq, json.loads(p)) for seq, p in rows)
                if not _is_typed_item_payload(payload)
            ]
            if limit is None or limit >= len(pairs):
                return pairs
            if limit <= 0:
                return []
            return pairs[-limit:]

        return await asyncio.to_thread(_read)

    async def replay_after(self, last_seq: int) -> list[tuple[int, SessionItem]]:
        """Return items strictly after ``last_seq``.

        Raises :class:`SessionForkError` if ``last_seq`` is non-zero and
        does not anchor an existing item.
        """
        if last_seq < 0:
            raise SessionForkError(f"invalid last_seq: {last_seq}")

        def _read() -> list[tuple[int, SessionItem]]:
            if last_seq == 0:
                rows = self._conn.execute(
                    "SELECT seq, payload FROM session_items WHERE session_id = ? ORDER BY seq ASC",
                    (self.session_id,),
                ).fetchall()
            else:
                anchor = self._conn.execute(
                    "SELECT 1 FROM session_items WHERE session_id = ? AND seq = ?",
                    (self.session_id, int(last_seq)),
                ).fetchone()
                if anchor is None:
                    raise SessionForkError(
                        f"last_seq {last_seq} not found in session {self.session_id}"
                    )
                rows = self._conn.execute(
                    "SELECT seq, payload FROM session_items "
                    "WHERE session_id = ? AND seq > ? ORDER BY seq ASC",
                    (self.session_id, int(last_seq)),
                ).fetchall()
            return [
                (int(seq), payload)
                for seq, payload in ((seq, json.loads(p)) for seq, p in rows)
                if not _is_typed_item_payload(payload)
            ]

        return await asyncio.to_thread(_read)

    async def fork(self, dest_session_id: str, src_seq: int = 0) -> str:
        """Branch this session into ``dest_session_id`` at ``src_seq``.

        ``src_seq=0`` copies the entire history. Validates the seq
        exists in the source; rejects pre-existing destinations.
        """
        if not dest_session_id:
            raise SessionForkError("dest_session_id is required")
        if dest_session_id == self.session_id:
            raise SessionForkError("src and dest must differ")
        if src_seq < 0:
            raise SessionForkError(f"invalid src_seq: {src_seq}")

        def _fork() -> str:
            with self._write_lock:
                exists = self._conn.execute(
                    "SELECT 1 FROM session_items WHERE session_id = ? LIMIT 1",
                    (dest_session_id,),
                ).fetchone()
                if exists is not None:
                    raise SessionForkError(f"destination session {dest_session_id} already exists")
                if src_seq > 0:
                    anchor = self._conn.execute(
                        "SELECT 1 FROM session_items WHERE session_id = ? AND seq = ?",
                        (self.session_id, int(src_seq)),
                    ).fetchone()
                    if anchor is None:
                        raise SessionForkError(
                            f"src_seq {src_seq} not found in session {self.session_id}"
                        )
                    rows = self._conn.execute(
                        "SELECT seq, payload, envelope FROM session_items "
                        "WHERE session_id = ? AND seq <= ? ORDER BY seq ASC",
                        (self.session_id, int(src_seq)),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT seq, payload, envelope FROM session_items "
                        "WHERE session_id = ? ORDER BY seq ASC",
                        (self.session_id,),
                    ).fetchall()
                if not rows:
                    raise SessionForkError(f"source session {self.session_id} is empty")
                # Emit a ForkItem at seq=0 (legacy add_items starts at 1
                # so 0 is reserved for fork markers). The envelope's
                # source is ``fork``.
                fork_at_seq = int(src_seq) if src_seq > 0 else int(rows[-1][0])
                fork_item = ForkItem(
                    agent_name="framework",
                    forked_from_session_id=self.session_id,
                    forked_at_seq=fork_at_seq,
                )
                fork_payload = json.dumps(
                    _item_dict_to_session_payload(item_to_dict(fork_item)),
                    ensure_ascii=False,
                )
                fork_env = make_envelope(seq=0, run_id="fork", source="fork")
                self._conn.execute(
                    "INSERT INTO session_items(session_id, seq, payload, envelope) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        dest_session_id,
                        0,
                        fork_payload,
                        json.dumps(envelope_to_dict(fork_env), ensure_ascii=False),
                    ),
                )
                # Seq numbers are preserved in the fork, so a client that
                # was tracking seq N in the source can keep that anchor.
                # The envelope column is copied verbatim — legacy NULL
                # stays NULL (synthesised on read), typed envelopes
                # survive intact.
                self._conn.executemany(
                    "INSERT INTO session_items(session_id, seq, payload, envelope) "
                    "VALUES (?, ?, ?, ?)",
                    [
                        (dest_session_id, int(seq), payload, envelope)
                        for seq, payload, envelope in rows
                    ],
                )
                return dest_session_id

        async with self._async_lock:
            return await asyncio.to_thread(_fork)

    # -- enveloped extensions --------------------------------------------

    async def add_enveloped(self, items: list[EnvelopedItem]) -> None:
        """Append :class:`EnvelopedItem`s; each envelope's ``seq`` is preserved.

        The caller owns seq assignment when going through this path —
        we do *not* read MAX(seq) first. That keeps the API honest:
        if a caller wants the session to assign seqs, they should use
        :meth:`add_items` (which always allocates fresh seqs).
        """
        if not items:
            return
        rows: list[tuple[str, int, str, str]] = []
        for env_item in items:
            payload = _item_dict_to_session_payload(item_to_dict(env_item.item))
            rows.append(
                (
                    self.session_id,
                    int(env_item.envelope.seq),
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(envelope_to_dict(env_item.envelope), ensure_ascii=False),
                )
            )

        def _write() -> None:
            with self._write_lock:
                self._conn.executemany(
                    "INSERT INTO session_items(session_id, seq, payload, envelope) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )

        async with self._async_lock:
            await asyncio.to_thread(_write)

    async def get_enveloped(
        self, limit: int | None = None, after_seq: int | None = None
    ) -> list[EnvelopedItem]:
        def _read() -> list[EnvelopedItem]:
            query = (
                "SELECT seq, payload, envelope, created_at FROM session_items WHERE session_id = ?"
            )
            params: list[Any] = [self.session_id]
            if after_seq is not None:
                query += " AND seq > ?"
                params.append(int(after_seq))
            query += " ORDER BY seq ASC"
            rows = self._conn.execute(query, params).fetchall()

            out: list[EnvelopedItem] = []
            for seq, payload_str, envelope_str, created_at in rows:
                payload = json.loads(payload_str)
                item = _payload_to_item(payload)
                if item is None:
                    # Legacy plain-dict row written via add_items —
                    # surface only typed items through this view.
                    continue
                if envelope_str:
                    env = envelope_from_dict(json.loads(envelope_str))
                else:
                    # Synthesise a recovery-source envelope from the
                    # row metadata so legacy rows still feed into
                    # derived_state without a separate code path.
                    env = make_envelope(
                        seq=int(seq),
                        run_id="legacy",
                        source="recovery",
                        ts=_julianday_to_iso(created_at),
                    )
                out.append(EnvelopedItem(envelope=env, item=item))
            if limit is None or limit >= len(out):
                return out
            if limit <= 0:
                return []
            return out[-limit:]

        return await asyncio.to_thread(_read)

    def close(self) -> None:
        with self._write_lock:
            self._conn.close()
