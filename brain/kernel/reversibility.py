"""Reversibility binding + accounting for governed tool execution (Survival Layer).

Prevention (the ExecPolicy / sandbox / approvals layer) shrinks the *chance* of a bad action. Reversibility bounds
its *cost* once committed. The data contracts live in
:mod:`brain.kernel.contracts` (:class:`ReversalSpec`, :class:`MutationRef`,
:class:`ReversalClass`); the vector budget lives in
:mod:`brain.kernel.run_context` (:class:`IrreversibilityBudget`). This module is
the runtime glue the :class:`~brain.kernel.tooling.executor.ToolExecutor` calls:

* :func:`bind_mutation_ref` — at commit, turn a successful tool call into a typed
  recovery pointer (reversal args + assumption refs captured *now*, not
  reconstructed later from logs).
* :func:`debit_irreversibility` — accrue un-undoable-consequence debt on the run.
* :func:`check_blast_radius` — bound count/value/subjects per run *before* the call.
* :class:`MutationStore` — durable ledger of mutations the Recovery Loop reads.

What this module deliberately does **not** do: execute any compensation. Binding,
accounting, and persistence only. The Recovery Loop is a separate module.

The kernel is a leaf layer, so prior-value capture (which is backed by
``background_sessions`` file checkpoints) is injected as a
:class:`PriorValueCapturer` protocol rather than imported here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable
from uuid import uuid4

from brain.kernel.contracts import (
    MutationRef,
    MutationState,
    ReversalClass,
    ToolResult,
    ToolSpec,
)
from brain.kernel.run_context import RunContext
from brain.kernel.sqlite_resilience import open_sqlite_with_wal_fallback

logger = logging.getLogger(__name__)

# Reserved keys a tool may place in its ``ToolResult.data`` to feed the
# reversal binder without changing the executor's generic signature. A
# tool that knows its prior value or external transaction id surfaces them
# here; the binder lifts them and strips nothing (data is returned as-is).
PRIOR_VALUE_DATA_KEY = "__prior_value_hash__"
EXTERNAL_REF_DATA_KEY = "__external_ref__"
SUBJECT_REF_DATA_KEY = "__subject_ref__"


# ---------------------------------------------------------------------------
# Prior-value capture (injected backend keeps the kernel a leaf layer)
# ---------------------------------------------------------------------------


@runtime_checkable
class PriorValueCapturer(Protocol):
    """Snapshots restorable prior state *before* a reversible mutation runs.

    Implementations return a stable handle/hash identifying the snapshot
    (e.g. a file-checkpoint id), or ``""`` when nothing was captured. The
    default :class:`NullCapturer` is a no-op so reversibility tracking works
    even when no checkpoint backend is wired.
    """

    def capture(self, tool_id: str, args: dict[str, Any]) -> str: ...


class NullCapturer:
    """No-op capturer — records no prior value."""

    def capture(self, tool_id: str, args: dict[str, Any]) -> str:  # noqa: D102
        return ""


# ---------------------------------------------------------------------------
# Binding
# ---------------------------------------------------------------------------


def _idempotency_key(call_id: str, tool_id: str, args: dict[str, Any]) -> str:
    """Derive a deterministic idempotency key for exactly-once compensation.

    Keyed on the original call so a Recovery-Loop retry of the *same* mutation
    re-derives the *same* key and the compensator can dedupe.
    """
    payload = json.dumps(args, sort_keys=True, default=str)
    digest = hashlib.sha256(f"{tool_id}\x00{call_id}\x00{payload}".encode()).hexdigest()
    return f"idem_{digest[:24]}"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def bind_mutation_ref(
    spec: ToolSpec,
    tool_id: str,
    args: dict[str, Any],
    result: ToolResult,
    ctx: RunContext,
    *,
    prior_value_hash: str = "",
    assumption_refs: list[str] | None = None,
    mutation_id: str | None = None,
) -> MutationRef | None:
    """Build the typed :class:`MutationRef` for a committed tool call.

    Returns ``None`` when there is nothing to recover — a read-only tool or a
    resolved-reversible no-op (``REVERSIBLE`` class with no inverse capability
    and no captured prior value). Otherwise binds reversal args and metadata at
    commit time so the Recovery Loop never reconstructs intent from logs.

    The mutation's initial :class:`MutationState` reflects whether a usable
    reversal handle exists *now*: ``REVERSAL_AVAILABLE`` when an inverse/
    compensation capability or a prior-value snapshot is on hand, else
    ``COMMITTED`` (irreversible, or compensable-but-undeclared).
    """
    reversal = spec.resolved_reversal()

    # Nothing to track for pure reads / reversible no-ops.
    if reversal.reversal_class is ReversalClass.REVERSIBLE:
        has_handle = bool(
            reversal.inverse_capability or reversal.requires_prior_value_capture or prior_value_hash
        )
        if not has_handle:
            return None

    reversal_capability = reversal.inverse_capability or reversal.compensation_capability

    expires_at = ""
    if reversal.reversal_window_ms is not None:
        expires_at = (
            datetime.now(timezone.utc) + timedelta(milliseconds=reversal.reversal_window_ms)
        ).isoformat()

    data = result.data if isinstance(result.data, dict) else {}
    subject_ref = str(data.get(SUBJECT_REF_DATA_KEY, ""))
    external_ref = str(data.get(EXTERNAL_REF_DATA_KEY, ""))
    if not prior_value_hash:
        prior_value_hash = str(data.get(PRIOR_VALUE_DATA_KEY, ""))

    has_handle = bool(reversal_capability or prior_value_hash)
    state = MutationState.REVERSAL_AVAILABLE if has_handle else MutationState.COMMITTED

    extra = {"mutation_id": mutation_id} if mutation_id else {}
    return MutationRef(
        **extra,
        original_call_id=result.call_id,
        tool_id=tool_id,
        subject_ref=subject_ref,
        reversal_class=reversal.reversal_class,
        reversal_capability=reversal_capability,
        reversal_args=dict(args),
        assumption_refs=list(assumption_refs or []),
        idempotency_key=_idempotency_key(result.call_id, tool_id, args),
        committed_at=_iso_now(),
        reversal_expires_at=expires_at,
        prior_value_hash=prior_value_hash,
        external_transaction_ref=external_ref,
        state=state,
    )


# ---------------------------------------------------------------------------
# Accounting
# ---------------------------------------------------------------------------


def debit_irreversibility(
    ctx: RunContext,
    spec: ToolSpec,
    value: float,
) -> Literal["ok", "escalate"]:
    """Accrue un-undoable-consequence debt for a committed call.

    The dimension is taken from ``spec.metadata["risk_dimension"]`` (one of
    money/comms/commitments/exposure/regulatory), defaulting to
    ``commitments``. The weight comes from the reversal class. Returns
    ``"escalate"`` when the run crosses a ceiling — a *signal*, not a denial.
    """
    reversal = spec.resolved_reversal()
    dimension = str(spec.metadata.get("risk_dimension", "commitments"))
    return ctx.irreversibility.debit(dimension, reversal.reversal_class.value, value)


def _mutation_value(spec: ToolSpec, args: dict[str, Any]) -> float:
    """Best-effort monetary/impact value of a call for budgeting.

    Looks for a tool-declared ``value_arg`` naming the argument that carries
    the value (e.g. refund amount); falls back to ``1.0`` (one unit of the
    chosen dimension) so count-based ceilings still bind.
    """
    value_arg = spec.metadata.get("value_arg")
    if value_arg and value_arg in args:
        try:
            return float(args[value_arg])
        except (TypeError, ValueError):
            return 1.0
    return 1.0


# ---------------------------------------------------------------------------
# Blast radius
# ---------------------------------------------------------------------------


def check_blast_radius(
    spec: ToolSpec,
    args: dict[str, Any],
    ctx: RunContext,
    store: MutationStore | None,
) -> str | None:
    """Return a denial reason if this call would exceed a per-run cap, else None.

    Counts prior *committed* mutations for ``(run_id, tool_id)`` in *store* and
    sums their values; enforces ``ReversalSpec.blast_radius``. Cheap and
    side-effect-free — the read-only Phase-1 check, before any reservation.

    PLANNED rows are excluded: a PLANNED row is a *provisional* hold taken by a
    concurrent in-flight call (see :meth:`MutationStore.reserve_blast_radius`)
    that releases on any non-commit, so it may never become real cap usage.
    Counting it here would let a doomed call's pending reservation deny a valid
    concurrent call. The atomic :meth:`MutationStore.reserve_blast_radius` (which
    *does* count PLANNED rows under its lock) is the authority for pending
    reservations and concurrent races.
    """
    radius = spec.resolved_reversal().blast_radius
    if radius.max_calls_per_run is None and radius.max_value_per_run is None:
        return None
    if store is None:
        return None

    prior = [
        m
        for m in store.query(run_id=ctx.run_id, tool_id=spec.tool_id)
        if m.state is not MutationState.PLANNED
    ]
    if radius.max_calls_per_run is not None and len(prior) >= radius.max_calls_per_run:
        return (
            f"blast-radius: {spec.tool_id} already ran {len(prior)} time(s) this run "
            f"(cap {radius.max_calls_per_run})."
        )
    if radius.max_value_per_run is not None:
        this_value = _mutation_value(spec, args)
        prior_value = sum(_value_of(m, spec) for m in prior)
        if prior_value + this_value > radius.max_value_per_run:
            return (
                f"blast-radius: {spec.tool_id} run value "
                f"{prior_value + this_value:g} would exceed cap {radius.max_value_per_run:g}."
            )
    return None


def _value_of(mutation: MutationRef, spec: ToolSpec) -> float:
    """Value of an already-recorded mutation, read the same way as the new call.

    ``bind_mutation_ref`` stores the original call args verbatim in
    ``reversal_args``, so the value lives under the tool's ``value_arg`` there —
    exactly where :func:`_mutation_value` looks for the incoming call. (The old
    implementation read a ``__value__`` key that was never written, so every
    prior mutation counted as 1.0 and value caps were bypassable.)
    """
    return _mutation_value(spec, mutation.reversal_args)


# ---------------------------------------------------------------------------
# Persistence — durable mutation ledger (the Recovery Loop reads this)
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mutations (
    mutation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    tool_id TEXT NOT NULL,
    original_call_id TEXT NOT NULL,
    reversal_class TEXT NOT NULL,
    state TEXT NOT NULL,
    committed_at TEXT NOT NULL,
    reversal_expires_at TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL,
    ref_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mutations_run_tool ON mutations(run_id, tool_id);
CREATE INDEX IF NOT EXISTS idx_mutations_state ON mutations(state);
"""


class MutationStore:
    """SQLite ledger of committed mutations and their lifecycle state.

    Self-managed schema (no migrator dependency, keeps the kernel a leaf) and
    opened through :func:`open_sqlite_with_wal_fallback` so it survives
    networked filesystems. Thread-safe via a process-local lock — tool waves
    run in threads.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._shared: sqlite3.Connection | None = None
        if self._db_path == ":memory:":
            # A shared in-memory DB must reuse one connection or the table
            # vanishes between calls.
            self._shared = self._open()
        self._ensure_schema()

    def _open(self) -> sqlite3.Connection:
        result = open_sqlite_with_wal_fallback(self._db_path, check_same_thread=False)
        conn = result.connection
        conn.row_factory = sqlite3.Row
        return conn

    def _conn(self) -> sqlite3.Connection:
        return self._shared if self._shared is not None else self._open()

    def _close(self, conn: sqlite3.Connection) -> None:
        if conn is not self._shared:
            conn.close()

    def _ensure_schema(self) -> None:
        with self._lock:
            conn = self._conn()
            try:
                conn.executescript(_SCHEMA)
                conn.commit()
            finally:
                self._close(conn)

    # -- write ---------------------------------------------------------------

    def emit(self, mutation: MutationRef, *, run_id: str) -> str:
        """Persist *mutation* for *run_id*; returns the mutation id."""
        with self._lock:
            conn = self._conn()
            try:
                conn.execute(
                    """INSERT OR REPLACE INTO mutations (
                        mutation_id, run_id, tool_id, original_call_id,
                        reversal_class, state, committed_at, reversal_expires_at,
                        idempotency_key, ref_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        mutation.mutation_id,
                        run_id,
                        mutation.tool_id,
                        mutation.original_call_id,
                        mutation.reversal_class.value,
                        mutation.state.value,
                        mutation.committed_at,
                        mutation.reversal_expires_at,
                        mutation.idempotency_key,
                        mutation.model_dump_json(),
                    ),
                )
                conn.commit()
            finally:
                self._close(conn)
        return mutation.mutation_id

    def transition(self, mutation_id: str, new_state: MutationState) -> bool:
        """Move *mutation_id* to *new_state* (and keep ref_json's state in sync)."""
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute(
                    "SELECT ref_json FROM mutations WHERE mutation_id = ?",
                    (mutation_id,),
                ).fetchone()
                if row is None:
                    return False
                ref = MutationRef.model_validate_json(row["ref_json"])
                ref.state = new_state
                conn.execute(
                    "UPDATE mutations SET state = ?, ref_json = ? WHERE mutation_id = ?",
                    (new_state.value, ref.model_dump_json(), mutation_id),
                )
                conn.commit()
                return True
            finally:
                self._close(conn)

    def compare_and_set_state(
        self,
        mutation_id: str,
        expected: tuple[MutationState, ...],
        new_state: MutationState,
    ) -> bool:
        """Atomically flip state to *new_state* iff it is currently in *expected*.

        The single conditional ``UPDATE ... WHERE state IN (...)`` under the
        store lock is a true compare-and-set: of two concurrent callers, exactly
        one sees ``rowcount == 1`` and wins the claim; the other sees ``0``.
        This is what makes reversal "compensate exactly once" hold under
        concurrency, not just sequentially.
        """
        expected_vals = [s.value for s in expected]
        placeholders = ",".join("?" for _ in expected_vals)
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute(
                    "SELECT ref_json FROM mutations WHERE mutation_id = ?",
                    (mutation_id,),
                ).fetchone()
                if row is None:
                    return False
                ref = MutationRef.model_validate_json(row["ref_json"])
                ref.state = new_state
                cur = conn.execute(
                    f"UPDATE mutations SET state = ?, ref_json = ? "
                    f"WHERE mutation_id = ? AND state IN ({placeholders})",
                    (new_state.value, ref.model_dump_json(), mutation_id, *expected_vals),
                )
                won = cur.rowcount == 1
                conn.commit()
                return won
            finally:
                self._close(conn)

    def state_of(self, mutation_id: str) -> MutationState | None:
        """Return the current persisted state of *mutation_id* (or None if absent)."""
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute(
                    "SELECT state FROM mutations WHERE mutation_id = ?",
                    (mutation_id,),
                ).fetchone()
            finally:
                self._close(conn)
        return MutationState(row["state"]) if row is not None else None

    def reserve_blast_radius(
        self,
        *,
        run_id: str,
        tool_id: str,
        args: dict[str, Any],
        spec: "ToolSpec",
    ) -> str | None:
        """Atomically check the per-run blast-radius cap and reserve a slot.

        This is the *enforceable* form of :func:`check_blast_radius`: the count +
        value of existing rows for ``(run_id, tool_id)`` is read and a PLANNED
        reservation row inserted **under a single store lock**, so two parallel
        calls cannot both see "0 prior" and both proceed. Returns:

        * ``""`` — no caps declared; allowed, nothing reserved.
        * a reservation id (str) — reserved; caller must later
          :meth:`commit <emit>` (re-emit with this id) on success or
          :meth:`release_reservation` on any non-committing exit.
        * ``None`` — the cap would be exceeded; denied.
        """
        radius = spec.resolved_reversal().blast_radius
        if radius.max_calls_per_run is None and radius.max_value_per_run is None:
            return ""

        this_value = _mutation_value(spec, args)
        with self._lock:
            conn = self._conn()
            try:
                rows = conn.execute(
                    "SELECT ref_json FROM mutations WHERE run_id = ? AND tool_id = ?",
                    (run_id, tool_id),
                ).fetchall()
                prior_count = len(rows)
                prior_value = 0.0
                for r in rows:
                    try:
                        ref = MutationRef.model_validate_json(r["ref_json"])
                        prior_value += _mutation_value(spec, ref.reversal_args)
                    except Exception:  # noqa: BLE001  # a bad row shouldn't break the cap
                        prior_value += 1.0
                if (
                    radius.max_calls_per_run is not None
                    and prior_count + 1 > radius.max_calls_per_run
                ):
                    return None
                if (
                    radius.max_value_per_run is not None
                    and prior_value + this_value > radius.max_value_per_run
                ):
                    return None

                reservation_id = f"mut_{uuid4().hex[:16]}"
                reservation = MutationRef(
                    mutation_id=reservation_id,
                    original_call_id="",
                    tool_id=tool_id,
                    reversal_class=spec.resolved_reversal().reversal_class,
                    reversal_args=dict(args),
                    idempotency_key=f"reserve_{reservation_id}",
                    state=MutationState.PLANNED,
                )
                conn.execute(
                    """INSERT INTO mutations (
                        mutation_id, run_id, tool_id, original_call_id,
                        reversal_class, state, committed_at, reversal_expires_at,
                        idempotency_key, ref_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        reservation_id,
                        run_id,
                        tool_id,
                        "",
                        reservation.reversal_class.value,
                        MutationState.PLANNED.value,
                        reservation.committed_at,
                        "",
                        reservation.idempotency_key,
                        reservation.model_dump_json(),
                    ),
                )
                conn.commit()
                return reservation_id
            finally:
                self._close(conn)

    def release_reservation(self, reservation_id: str) -> bool:
        """Delete a PLANNED blast-radius reservation (no-op if already committed).

        Only deletes while the row is still PLANNED, so a reservation that was
        committed (emitted as a real mutation) is never removed by a late release.
        """
        if not reservation_id:
            return False
        with self._lock:
            conn = self._conn()
            try:
                cur = conn.execute(
                    "DELETE FROM mutations WHERE mutation_id = ? AND state = ?",
                    (reservation_id, MutationState.PLANNED.value),
                )
                conn.commit()
                return cur.rowcount == 1
            finally:
                self._close(conn)

    # -- read ----------------------------------------------------------------

    def query(
        self,
        *,
        run_id: str | None = None,
        tool_id: str | None = None,
        state: MutationState | None = None,
        in_window: bool = False,
    ) -> list[MutationRef]:
        """Return matching mutations, newest first.

        ``in_window=True`` filters to mutations whose ``reversal_expires_at`` is
        unset or still in the future — the set the Recovery Loop may safely act on.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if tool_id is not None:
            clauses.append("tool_id = ?")
            params.append(tool_id)
        if state is not None:
            clauses.append("state = ?")
            params.append(state.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT ref_json, reversal_expires_at FROM mutations {where} ORDER BY committed_at DESC"

        with self._lock:
            conn = self._conn()
            try:
                rows = conn.execute(sql, params).fetchall()
            finally:
                self._close(conn)

        now_iso = _iso_now()
        out: list[MutationRef] = []
        for row in rows:
            if in_window:
                expires = row["reversal_expires_at"]
                if expires and expires <= now_iso:
                    continue
            out.append(MutationRef.model_validate_json(row["ref_json"]))
        return out
