"""Structured tool-decision audit trail.

Every tool invocation produces one :class:`ToolDecisionAudit` row,
written JSONL to ``<profile_home>/audit/tool_decisions-YYYY-MM-DD.jsonl``
(daily rolling). Compliance use-cases: *who* invoked *what*, with *which
arguments* (redacted), under which *policy decision*, with *which
justifications*, and how the run resolved.

Design contract:

* **Never aborts a run.** Writer failures (disk full, permission
  denied, racing rotation) are logged at WARNING and swallowed. Audit
  is observation-first plumbing.
* **Append-only.** Each call to :meth:`AuditLogWriter.write` opens the
  daily file ``O_APPEND``, flocks it on POSIX (in-process
  :class:`threading.Lock` on Windows), writes one JSON line + newline,
  closes. Concurrent appends from multiple processes don't interleave
  partial lines.
* **Daily rotation.** The filename embeds the UTC date; rotation is
  decided per ``write`` by checking the current UTC date — no cron, no
  background thread.
* **Secret-safe.** Arguments are scrubbed through the default
  :class:`SecretRedactor` before persistence. Raw values never touch
  the file.
* **Join on call_id.** :class:`DecisionAuditHook` builds one terminal
  row per tool call by joining the ``PRE_TOOL_USE`` / optional
  ``PERMISSION_REQUEST`` / ``POST_TOOL_USE`` triple by ``call_id``. If
  ``POST`` never arrives (run crashed), an in-flight reaper emits the
  partial row with ``outcome="abandoned"`` after a deadline.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from brain.kernel import profile_home as _profile_home_mod
from brain.kernel.hooks import (
    HookOutcome,
    HookResult,
    PermissionRequestPayload,
    PostToolUsePayload,
    PreToolUsePayload,
)
from brain.kernel.secret_redactor import DEFAULT_SECRET_RULES, SecretRedactor

__all__ = [
    "AuditLogWriter",
    "DecisionAuditHook",
    "ToolDecisionAudit",
    "get_default_audit_writer",
    "reset_default_audit_writer",
    "redact_value",
]

_LOG = logging.getLogger("brain.kernel.audit")


# ---------------------------------------------------------------------------
# Redaction helpers — scrub secrets in arbitrarily nested arg/output blobs.
# ---------------------------------------------------------------------------


_DEFAULT_REDACTOR = SecretRedactor(DEFAULT_SECRET_RULES)


def redact_value(value: Any, *, redactor: SecretRedactor | None = None) -> Any:
    """Walk *value* and scrub every string leaf through *redactor*.

    Used for both the ``arguments`` dict (always) and the ``output``
    blob (when terminal POST_TOOL_USE writes it). dict keys are not
    touched — only values — to keep audit queries against well-known
    keys (``recipient``, ``host``) stable.
    """

    r = redactor or _DEFAULT_REDACTOR
    if isinstance(value, str):
        return r.redact(value)
    if isinstance(value, dict):
        return {k: redact_value(v, redactor=r) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        seq = [redact_value(v, redactor=r) for v in value]
        return type(value)(seq) if isinstance(value, tuple) else seq
    return value


# ---------------------------------------------------------------------------
# Record
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolDecisionAudit:
    """One row in the tool-decision audit log.

    Fields mirror SOC2 narrative requirements: *who* (agent_name +
    run_id + trace_id), *what* (tool_name + call_id +
    arguments_redacted + capabilities), *why* (decision +
    matched_rules + justifications + heuristic_applied + approver),
    and *how it ended* (outcome + elapsed_ms + error).
    """

    ts: str
    run_id: str
    trace_id: str | None
    agent_name: str
    tool_name: str
    call_id: str
    arguments_redacted: dict[str, Any]
    decision: str  # "allow" | "prompt" | "forbidden"
    matched_rules: tuple[str, ...]
    justifications: tuple[str, ...]
    heuristic_applied: bool
    capabilities: dict[str, bool] | None
    approver: str | None  # "policy:always" | "user" | None
    outcome: str  # "succeeded" | "failed" | "rejected" | "pending" | "abandoned"
    elapsed_ms: float | None
    error: str | None

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_jsonl(self) -> str:
        """Return a single-line JSON encoding (no trailing newline)."""

        payload = asdict(self)
        # tuples → lists for JSON
        payload["matched_rules"] = list(self.matched_rules)
        payload["justifications"] = list(self.justifications)
        return json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False)

    @classmethod
    def from_jsonl(cls, line: str) -> "ToolDecisionAudit":
        """Inverse of :meth:`to_jsonl`. Raises on malformed input."""

        raw = json.loads(line)
        return cls(
            ts=str(raw["ts"]),
            run_id=str(raw["run_id"]),
            trace_id=raw.get("trace_id"),
            agent_name=str(raw["agent_name"]),
            tool_name=str(raw["tool_name"]),
            call_id=str(raw["call_id"]),
            arguments_redacted=dict(raw.get("arguments_redacted") or {}),
            decision=str(raw["decision"]),
            matched_rules=tuple(raw.get("matched_rules") or ()),
            justifications=tuple(raw.get("justifications") or ()),
            heuristic_applied=bool(raw.get("heuristic_applied", False)),
            capabilities=raw.get("capabilities"),
            approver=raw.get("approver"),
            outcome=str(raw.get("outcome", "pending")),
            elapsed_ms=raw.get("elapsed_ms"),
            error=raw.get("error"),
        )


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


# Default audit directory: ``<kernel_home.root>/audit``. We pick a sibling
# of cache_dir / state_dir so audit data is preserved by backups even when
# caches are pruned.
def _default_audit_dir() -> Path:
    # Module-qualified call so monkeypatch.setattr(profile_home,
    # "current_kernel_home", ...) in tests is visible here.
    return _profile_home_mod.current_kernel_home().root / "audit"


class _PosixFlock:
    """Best-effort POSIX flock context manager. No-op on Windows."""

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._locked = False

    def __enter__(self) -> "_PosixFlock":
        if sys.platform == "win32":  # pragma: no cover - POSIX-only behaviour
            return self
        try:
            import fcntl

            fcntl.flock(self._fd, fcntl.LOCK_EX)
            self._locked = True
        except OSError as exc:
            _LOG.warning("audit: flock acquire failed (continuing unlocked): %s", exc)
        return self

    def __exit__(self, *_exc) -> None:
        if not self._locked or sys.platform == "win32":  # pragma: no cover
            return
        try:
            import fcntl

            fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass


class AuditLogWriter:
    """Daily-rolling JSONL writer for :class:`ToolDecisionAudit` rows.

    Append-safe across processes via ``fcntl.flock`` on POSIX; falls
    back to an in-process :class:`threading.Lock` on Windows (the spec
    is single-process there). Write failures are *logged*, not raised
    — audit must never crash a run.

    Customise the destination via *audit_dir*; default is
    ``<kernel_home.root>/audit``. Use *filename_prefix* to keep
    multiple audit streams (e.g. ``tool_decisions``, ``network``) in
    the same directory without colliding.
    """

    def __init__(
        self,
        *,
        audit_dir: Path | None = None,
        filename_prefix: str = "tool_decisions",
    ) -> None:
        self._dir = Path(audit_dir) if audit_dir is not None else _default_audit_dir()
        self._prefix = filename_prefix
        # Windows fallback + general-purpose serialisation of the
        # write() public surface (the rotation check + open is small but
        # still benefits from in-process serialisation so the same
        # thread doesn't race itself opening two fds).
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Path resolution
    # ------------------------------------------------------------------

    def path_for(self, target_date: date | None = None) -> Path:
        """Return the on-disk path the writer would use for *target_date*."""

        d = target_date or _today_utc()
        return self._dir / f"{self._prefix}-{d.isoformat()}.jsonl"

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def write(self, record: ToolDecisionAudit) -> None:
        """Atomically append *record* as one JSONL line.

        Failure modes are logged at WARNING and never raised. The
        intent is: a misconfigured audit dir or a transient disk
        error must not break a real run that the user cares about.
        """

        try:
            line = record.to_jsonl() + "\n"
        except (TypeError, ValueError) as exc:
            _LOG.warning("audit: failed to serialise record %s: %s", record.call_id, exc)
            return

        try:
            with self._lock:
                self._dir.mkdir(parents=True, exist_ok=True)
                path = self.path_for()
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    with _PosixFlock(fd):
                        # O_APPEND is atomic for writes <= PIPE_BUF on
                        # POSIX, and the flock guarantees no other
                        # process is mid-write. On Windows we rely on
                        # the in-process Lock above.
                        os.write(fd, line.encode("utf-8"))
                finally:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
        except OSError as exc:
            _LOG.warning(
                "audit: append failed (call_id=%s path=%s): %s",
                record.call_id,
                self.path_for(),
                exc,
            )

    # ------------------------------------------------------------------
    # Query (streaming, simple filters)
    # ------------------------------------------------------------------

    def query(
        self,
        *,
        date: date | None = None,  # noqa: A002 - shadowing stdlib name is intentional
        tool_name: str | None = None,
        decision: str | None = None,
        run_id: str | None = None,
    ) -> Iterator[ToolDecisionAudit]:
        """Stream rows from the daily file matching the given filters.

        Designed for ad-hoc audit queries (``sb audit query …`` later).
        Skips malformed rows with a WARNING log so one corrupt line
        doesn't shadow the rest.
        """

        path = self.path_for(date)
        if not path.exists():
            return
        try:
            handle = path.open("r", encoding="utf-8")
        except OSError as exc:
            _LOG.warning("audit: query open failed for %s: %s", path, exc)
            return

        with handle:
            for raw in handle:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    row = ToolDecisionAudit.from_jsonl(raw)
                except (json.JSONDecodeError, KeyError, TypeError) as exc:
                    _LOG.warning("audit: skipped malformed row in %s: %s", path, exc)
                    continue
                if tool_name is not None and row.tool_name != tool_name:
                    continue
                if decision is not None and row.decision != decision:
                    continue
                if run_id is not None and row.run_id != run_id:
                    continue
                yield row


# ---------------------------------------------------------------------------
# Process singleton
# ---------------------------------------------------------------------------


_DEFAULT_WRITER: AuditLogWriter | None = None
_DEFAULT_WRITER_LOCK = threading.Lock()


def get_default_audit_writer() -> AuditLogWriter:
    """Return the process-wide default writer (created on first call)."""

    global _DEFAULT_WRITER
    if _DEFAULT_WRITER is None:
        with _DEFAULT_WRITER_LOCK:
            if _DEFAULT_WRITER is None:
                _DEFAULT_WRITER = AuditLogWriter()
    return _DEFAULT_WRITER


def reset_default_audit_writer() -> None:
    """Clear the process-wide writer (re-resolved on next get). For tests."""

    global _DEFAULT_WRITER
    with _DEFAULT_WRITER_LOCK:
        _DEFAULT_WRITER = None


# ---------------------------------------------------------------------------
# Hook integration
# ---------------------------------------------------------------------------


# Default deadline for the in-flight reaper: 30 seconds without a
# POST_TOOL_USE means we treat the call as abandoned (run crashed,
# tool deadlocked, etc.) and emit a terminal record with
# ``outcome="abandoned"`` so the audit trail isn't dangling. Callers
# can tune this with :attr:`DecisionAuditHook.abandon_after_s`.
_DEFAULT_ABANDON_AFTER_S: float = 30.0


@dataclass
class _InFlight:
    """Mutable in-flight record kept between PRE and POST hooks."""

    started_monotonic: float
    deadline_monotonic: float
    record: ToolDecisionAudit


class DecisionAuditHook:
    """Joins ``PRE`` / ``PERMISSION`` / ``POST`` events into a single audit row.

    Lifecycle:

    * ``PRE_TOOL_USE`` opens an in-flight record with
      ``outcome="pending"``. ``arguments`` are redacted immediately.
    * ``PERMISSION_REQUEST`` updates the in-flight ``approver``
      candidate (so a row that's only ever PRE→PERMISSION → run dies
      still records that approval was requested).
    * ``POST_TOOL_USE`` mints the terminal row: ``elapsed_ms`` from
      the wall clock since PRE, ``outcome`` from ``success``,
      ``error`` from the payload, output not persisted (per spec).
      Emits the row via :meth:`AuditLogWriter.write`, then drops the
      in-flight entry.

    The reaper is *sync-friendly*. Tests can advance the clock by
    passing a custom ``clock`` callable; production callers can also
    invoke :meth:`reap_abandoned` periodically (the hook does so
    opportunistically on every PRE).

    Return value is always ``HookResult.CONTINUE`` — audit must never
    abort a run.
    """

    def __init__(
        self,
        *,
        writer: AuditLogWriter | None = None,
        abandon_after_s: float = _DEFAULT_ABANDON_AFTER_S,
        clock: "callable | None" = None,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self._writer = writer or get_default_audit_writer()
        self._abandon_after_s = float(abandon_after_s)
        self._clock = clock or time.monotonic
        self._redactor = redactor or _DEFAULT_REDACTOR
        self._inflight: dict[str, _InFlight] = {}
        self._inflight_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public accessors (mostly for tests)
    # ------------------------------------------------------------------

    @property
    def writer(self) -> AuditLogWriter:
        return self._writer

    def inflight_count(self) -> int:
        with self._inflight_lock:
            return len(self._inflight)

    # ------------------------------------------------------------------
    # Lifecycle hooks
    # ------------------------------------------------------------------

    async def on_pre_tool_use(self, payload: PreToolUsePayload) -> HookOutcome:
        call_id = payload.call_id or ""
        now = self._clock()
        redacted_args = redact_value(payload.arguments or {}, redactor=self._redactor)
        record = ToolDecisionAudit(
            ts=payload.ts or _iso_now(),
            run_id=payload.run_id,
            trace_id=None,
            agent_name=payload.agent_name,
            tool_name=payload.tool_name,
            call_id=call_id,
            arguments_redacted=redacted_args,
            decision="allow",  # default; PERMISSION_REQUEST may upgrade to "prompt"
            matched_rules=(),
            justifications=(),
            heuristic_applied=False,
            capabilities=None,
            approver=None,
            outcome="pending",
            elapsed_ms=None,
            error=None,
        )
        if call_id:
            with self._inflight_lock:
                self._inflight[call_id] = _InFlight(
                    started_monotonic=now,
                    deadline_monotonic=now + self._abandon_after_s,
                    record=record,
                )
        # Opportunistic reaper sweep — sync, cheap, bounded by in-flight count.
        self.reap_abandoned()
        return HookOutcome(result=HookResult.CONTINUE)

    async def on_permission_request(
        self, payload: PermissionRequestPayload
    ) -> HookOutcome:
        call_id = payload.call_id or ""
        if not call_id:
            return HookOutcome(result=HookResult.CONTINUE)
        with self._inflight_lock:
            entry = self._inflight.get(call_id)
            if entry is None:
                # PERMISSION arrived before PRE (or after the row was
                # already terminated). Synthesise a minimal in-flight
                # row so POST has something to merge with. Mark decision
                # as "prompt" since approval was clearly solicited.
                redacted_args = redact_value(
                    payload.arguments or {}, redactor=self._redactor
                )
                now = self._clock()
                record = ToolDecisionAudit(
                    ts=payload.ts or _iso_now(),
                    run_id=payload.run_id,
                    trace_id=None,
                    agent_name=payload.agent_name,
                    tool_name=payload.tool_name,
                    call_id=call_id,
                    arguments_redacted=redacted_args,
                    decision="prompt",
                    matched_rules=(),
                    justifications=(payload.justification,)
                    if payload.justification
                    else (),
                    heuristic_applied=False,
                    capabilities=None,
                    approver="user",
                    outcome="pending",
                    elapsed_ms=None,
                    error=None,
                )
                self._inflight[call_id] = _InFlight(
                    started_monotonic=now,
                    deadline_monotonic=now + self._abandon_after_s,
                    record=record,
                )
                return HookOutcome(result=HookResult.CONTINUE)

            justifications = entry.record.justifications
            if payload.justification:
                justifications = (*justifications, payload.justification)
            entry.record = replace(
                entry.record,
                decision="prompt",
                approver="user",
                justifications=justifications,
            )
        return HookOutcome(result=HookResult.CONTINUE)

    async def on_post_tool_use(self, payload: PostToolUsePayload) -> HookOutcome:
        call_id = payload.call_id or ""
        now = self._clock()
        with self._inflight_lock:
            entry = self._inflight.pop(call_id, None) if call_id else None

        if entry is None:
            # POST without a recorded PRE — emit a best-effort terminal
            # row anyway so the trail isn't lost. Decision is "allow"
            # by default (we never saw the upstream gate).
            terminal = ToolDecisionAudit(
                ts=payload.ts or _iso_now(),
                run_id=payload.run_id,
                trace_id=None,
                agent_name=payload.agent_name,
                tool_name=payload.tool_name,
                call_id=call_id,
                arguments_redacted={},
                decision="allow",
                matched_rules=(),
                justifications=(),
                heuristic_applied=False,
                capabilities=None,
                approver=None,
                outcome=_outcome_from_post(payload),
                elapsed_ms=float(payload.latency_ms) if payload.latency_ms else None,
                error=payload.error,
            )
        else:
            elapsed_ms = float(payload.latency_ms) if payload.latency_ms else (
                (now - entry.started_monotonic) * 1000.0
            )
            terminal = replace(
                entry.record,
                outcome=_outcome_from_post(payload),
                elapsed_ms=elapsed_ms,
                error=payload.error,
            )
        self._writer.write(terminal)
        return HookOutcome(result=HookResult.CONTINUE)

    # ------------------------------------------------------------------
    # Reaper (sync-friendly)
    # ------------------------------------------------------------------

    def reap_abandoned(self) -> int:
        """Emit ``outcome="abandoned"`` rows for any expired in-flight entries.

        Returns the number of rows reaped. Cheap to call in a hot path
        — runs in O(in-flight count) and is bounded by the typical
        number of concurrent tool calls. Tests advance the injected
        clock and call this manually.
        """

        now = self._clock()
        abandoned: list[_InFlight] = []
        with self._inflight_lock:
            for call_id, entry in list(self._inflight.items()):
                if entry.deadline_monotonic <= now:
                    abandoned.append(entry)
                    del self._inflight[call_id]
        for entry in abandoned:
            elapsed_ms = (now - entry.started_monotonic) * 1000.0
            terminal = replace(
                entry.record,
                outcome="abandoned",
                elapsed_ms=elapsed_ms,
                error="run terminated before POST_TOOL_USE",
            )
            self._writer.write(terminal)
        return len(abandoned)


def _outcome_from_post(payload: PostToolUsePayload) -> str:
    """Map a POST_TOOL_USE payload onto the audit outcome vocabulary."""

    if payload.success:
        return "succeeded"
    # Heuristic: explicit "rejected" error text from approvals layer
    # surfaces as ``outcome="rejected"`` so dashboards can distinguish
    # approval refusals from genuine failures.
    err = (payload.error or "").lower()
    if "reject" in err or "denied" in err:
        return "rejected"
    return "failed"
