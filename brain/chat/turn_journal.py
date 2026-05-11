"""Structured per-turn journal for `sb chat` reliability diagnostics.

:class:`TurnJournal` writes one row per turn to the ``chat_turn_journal``
SQLite table (migration 048).  It is deliberately *separate* from
:class:`brain.state.EventLog` so the schema can evolve independently.

Usage (called by :class:`brain.chat.transport.ChatTransport`)::

    journal = TurnJournal(event_log)

    # At turn start:
    row_id = journal.record_start(turn_id, session_id, provider, model_requested)

    # During the turn (optional):
    journal.record_transport_warning(turn_id, warning_type, detail, elapsed_ms)

    # At turn end:
    journal.record_end(turn_id, result_or_exception)

Diagnostic queries are exposed by :class:`brain.chat.commands.diag.DiagCommand`.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lightweight result summary (avoids importing TurnResult here)
# ---------------------------------------------------------------------------


@dataclass
class TurnSummary:
    """Subset of TurnResult fields needed for journaling."""

    terminal_reason: str = "end_turn"
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    num_turns: int = 0  # LLM round-trips
    degraded: bool = False
    degradation_reason: str = ""
    responding_provider: str = ""
    tool_trace: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# TurnJournal
# ---------------------------------------------------------------------------


class TurnJournal:
    """Write structured per-turn rows to ``chat_turn_journal``.

    Thread-safe for concurrent use from the REPL thread.
    """

    def __init__(self, event_log: Any) -> None:
        """
        Args:
            event_log: ``brain.state.EventLog`` instance — used only for
                       its ``db_path`` attribute so we write to the same DB.
        """
        self._db_path: Path = getattr(event_log, "db_path", None)  # type: ignore[assignment]
        self._ready = False
        if self._db_path is not None:
            try:
                self._ensure_schema()
                self._ready = True
            except Exception as exc:
                logger.warning("TurnJournal: schema init failed — journaling disabled: %s", exc)

        # In-flight per-turn state: turn_id → dict accumulator
        self._active: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        """Run migration 048 if needed (idempotent — uses CREATE IF NOT EXISTS)."""
        sql_path = (
            Path(__file__).resolve().parent.parent
            / "db"
            / "migrations"
            / "048_chat_turn_journal.sql"
        )
        if not sql_path.exists():
            return
        ddl = sql_path.read_text()
        conn = sqlite3.connect(str(self._db_path))
        try:
            conn.executescript(ddl)
            conn.commit()
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def record_start(
        self,
        turn_id: str,
        session_id: str,
        provider: str,
        model_requested: str,
        trace_id: str = "",
    ) -> None:
        """Record that a turn has started.  Call before the LLM request."""
        if not self._ready:
            return
        now = datetime.now(timezone.utc).isoformat()
        self._active[turn_id] = {
            "turn_id": turn_id,
            "session_id": session_id,
            "trace_id": trace_id,
            "provider": provider,
            "model_requested": model_requested,
            "model_actual": provider,
            "phase": "connecting",
            "retry_index": 0,
            "fallback_reason": "",
            "abort_reason": "",
            "latency_ms": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "num_llm_calls": 0,
            "terminal_reason": "",
            "degraded": 0,
            "transport_warnings": [],
            "tool_summary": [],
            "created_at": now,
            "_start_monotonic": time.monotonic(),
        }
        try:
            conn = self._conn()
            try:
                conn.execute(
                    """
                    INSERT INTO chat_turn_journal
                      (turn_id, session_id, trace_id, provider, model_requested,
                       model_actual, phase, created_at)
                    VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (
                        turn_id,
                        session_id,
                        trace_id,
                        provider,
                        model_requested,
                        provider,
                        "connecting",
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("TurnJournal.record_start failed: %s", exc)

    def record_transport_warning(
        self, turn_id: str, warning_type: str, detail: str, elapsed_ms: int
    ) -> None:
        """Record a transport warning (stall, slow first byte, etc.)."""
        acc = self._active.get(turn_id)
        if acc is not None:
            acc["transport_warnings"].append(
                {"type": warning_type, "detail": detail, "elapsed_ms": elapsed_ms}
            )

    def record_fallback(
        self,
        turn_id: str,
        primary_provider: str,
        fallback_provider: str,
        reason: str,
    ) -> None:
        """Record that a provider fallback was applied."""
        acc = self._active.get(turn_id)
        if acc is not None:
            acc["fallback_reason"] = f"{primary_provider}→{fallback_provider}:{reason}"
            acc["degraded"] = 1
            acc["model_actual"] = fallback_provider

    def record_tool_event(
        self,
        turn_id: str,
        tool_name: str,
        tool_call_id: str,
        status: str,
        latency_ms: int = 0,
    ) -> None:
        """Record a single tool call outcome in the turn's tool summary."""
        acc = self._active.get(turn_id)
        if acc is not None:
            acc["tool_summary"].append(
                {
                    "name": tool_name,
                    "call_id": tool_call_id,
                    "status": status,
                    "latency_ms": latency_ms,
                }
            )

    def record_end(
        self,
        turn_id: str,
        summary: TurnSummary | None = None,
        abort_reason: str = "",
    ) -> None:
        """Record that a turn has finished (success, failure, or cancellation)."""
        if not self._ready:
            self._active.pop(turn_id, None)
            return
        acc = self._active.pop(turn_id, None)
        if acc is None:
            return

        # Merge in summary data
        now = datetime.now(timezone.utc).isoformat()
        elapsed = time.monotonic() - acc.get("_start_monotonic", time.monotonic())
        latency_ms = int(elapsed * 1000)

        if summary is not None:
            latency_ms = summary.latency_ms or latency_ms
            acc["input_tokens"] = summary.input_tokens
            acc["output_tokens"] = summary.output_tokens
            acc["num_llm_calls"] = summary.num_turns
            acc["terminal_reason"] = summary.terminal_reason
            if summary.degraded:
                acc["degraded"] = 1
                if summary.degradation_reason:
                    acc["fallback_reason"] = acc["fallback_reason"] or summary.degradation_reason
                if summary.responding_provider:
                    acc["model_actual"] = summary.responding_provider

        acc["latency_ms"] = latency_ms
        acc["abort_reason"] = abort_reason or acc.get("abort_reason", "")
        acc["phase"] = "done"

        warnings_json = json.dumps(acc.get("transport_warnings", []))
        tool_json = json.dumps(acc.get("tool_summary", []))

        try:
            conn = self._conn()
            try:
                conn.execute(
                    """
                    UPDATE chat_turn_journal SET
                      model_actual=?, phase=?, fallback_reason=?, abort_reason=?,
                      latency_ms=?, input_tokens=?, output_tokens=?, num_llm_calls=?,
                      terminal_reason=?, degraded=?,
                      transport_warnings_json=?, tool_summary_json=?,
                      completed_at=?
                    WHERE turn_id=?
                    """,
                    (
                        acc["model_actual"],
                        "done",
                        acc["fallback_reason"],
                        acc["abort_reason"],
                        latency_ms,
                        acc["input_tokens"],
                        acc["output_tokens"],
                        acc["num_llm_calls"],
                        acc["terminal_reason"],
                        acc["degraded"],
                        warnings_json,
                        tool_json,
                        now,
                        turn_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("TurnJournal.record_end failed: %s", exc)

    # ------------------------------------------------------------------
    # Diagnostic queries
    # ------------------------------------------------------------------

    def query_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the most recent N turns from the journal."""
        if not self._ready:
            return []
        cols = [
            "turn_id",
            "session_id",
            "provider",
            "model_requested",
            "model_actual",
            "phase",
            "fallback_reason",
            "abort_reason",
            "terminal_reason",
            "latency_ms",
            "input_tokens",
            "output_tokens",
            "num_llm_calls",
            "degraded",
            "transport_warnings_json",
            "tool_summary_json",
            "created_at",
            "completed_at",
        ]
        try:
            conn = self._conn()
            try:
                rows = conn.execute(
                    f"""
                    SELECT {", ".join(cols)}
                    FROM chat_turn_journal
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            finally:
                conn.close()
            return [_row_to_dict(r, cols) for r in rows]
        except Exception as exc:
            logger.debug("TurnJournal.query_recent failed: %s", exc)
            return []

    def query_session_recent(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """Return the most recent N turns for one chat session."""
        if not self._ready:
            return []
        normalized_session_id = str(session_id or "").strip()
        if not normalized_session_id:
            return []
        cols = [
            "turn_id",
            "session_id",
            "provider",
            "model_requested",
            "model_actual",
            "phase",
            "fallback_reason",
            "abort_reason",
            "terminal_reason",
            "latency_ms",
            "input_tokens",
            "output_tokens",
            "num_llm_calls",
            "degraded",
            "transport_warnings_json",
            "tool_summary_json",
            "created_at",
            "completed_at",
        ]
        try:
            conn = self._conn()
            try:
                rows = conn.execute(
                    f"""
                    SELECT {", ".join(cols)}
                    FROM chat_turn_journal
                    WHERE session_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (normalized_session_id, max(1, int(limit))),
                ).fetchall()
            finally:
                conn.close()
            return [_row_to_dict(r, cols) for r in rows]
        except Exception as exc:
            logger.debug("TurnJournal.query_session_recent failed: %s", exc)
            return []

    def query_degraded(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return turns where a fallback or degradation was applied."""
        if not self._ready:
            return []
        cols = [
            "turn_id",
            "session_id",
            "provider",
            "model_requested",
            "model_actual",
            "fallback_reason",
            "abort_reason",
            "terminal_reason",
            "latency_ms",
            "degraded",
            "transport_warnings_json",
            "created_at",
        ]
        try:
            conn = self._conn()
            try:
                rows = conn.execute(
                    f"""
                    SELECT {", ".join(cols)}
                    FROM chat_turn_journal
                    WHERE degraded = 1 OR fallback_reason != '' OR abort_reason != ''
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            finally:
                conn.close()
            return [_row_to_dict(r, cols) for r in rows]
        except Exception as exc:
            logger.debug("TurnJournal.query_degraded failed: %s", exc)
            return []

    def query_stalls(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return turns that had transport warnings (suspected stalls)."""
        if not self._ready:
            return []
        cols = [
            "turn_id",
            "session_id",
            "provider",
            "transport_warnings_json",
            "latency_ms",
            "created_at",
        ]
        try:
            conn = self._conn()
            try:
                rows = conn.execute(
                    f"""
                    SELECT {", ".join(cols)}
                    FROM chat_turn_journal
                    WHERE transport_warnings_json != '[]'
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            finally:
                conn.close()
            return [_row_to_dict(r, cols) for r in rows]
        except Exception as exc:
            logger.debug("TurnJournal.query_stalls failed: %s", exc)
            return []

    def query_tool_stats(self) -> dict[str, Any]:
        """Return per-tool call counts, failure counts, avg latency."""
        if not self._ready:
            return {}
        try:
            conn = self._conn()
            try:
                rows = conn.execute(
                    """
                    SELECT tool_summary_json FROM chat_turn_journal
                    WHERE tool_summary_json != '[]'
                    ORDER BY created_at DESC
                    LIMIT 500
                    """
                ).fetchall()
            finally:
                conn.close()

            calls_by_key: dict[tuple[str, str], dict[str, Any]] = {}
            for (ts_json,) in rows:
                try:
                    tool_events = json.loads(ts_json)
                except json.JSONDecodeError:
                    continue
                if not isinstance(tool_events, list):
                    continue
                for idx, ev in enumerate(tool_events):
                    if not isinstance(ev, dict):
                        continue
                    name = str(ev.get("name") or "unknown")
                    call_id = str(ev.get("call_id") or "").strip() or f"event:{idx}"
                    call_key = (name, call_id)
                    call = calls_by_key.setdefault(
                        call_key,
                        {"name": name, "statuses": [], "latencies": []},
                    )
                    call["statuses"].append(str(ev.get("status") or "unknown"))
                    call["latencies"].append(int(ev.get("latency_ms") or 0))

            stats: dict[str, dict[str, Any]] = {}
            success_statuses = {"completed", "success", "ok"}
            for call in calls_by_key.values():
                name = call["name"]
                if name not in stats:
                    stats[name] = {"calls": 0, "failures": 0, "total_latency_ms": 0}
                stats[name]["calls"] += 1
                terminal_statuses = [status for status in call["statuses"] if status != "requested"]
                final_status = terminal_statuses[-1] if terminal_statuses else ""
                if final_status not in success_statuses:
                    stats[name]["failures"] += 1
                stats[name]["total_latency_ms"] += max(call["latencies"] or [0])

            for name, s in stats.items():
                s["avg_latency_ms"] = s["total_latency_ms"] // s["calls"] if s["calls"] else 0
            return stats
        except Exception as exc:
            logger.debug("TurnJournal.query_tool_stats failed: %s", exc)
            return {}

    def query_summary(self) -> dict[str, Any]:
        """Return aggregate session health metrics."""
        if not self._ready:
            return {}
        try:
            conn = self._conn()
            try:
                row = conn.execute(
                    """
                    SELECT
                      COUNT(*) as total_turns,
                      SUM(CASE WHEN degraded=1 THEN 1 ELSE 0 END) as degraded_turns,
                      SUM(CASE WHEN abort_reason != '' THEN 1 ELSE 0 END) as aborted_turns,
                      SUM(CASE WHEN transport_warnings_json != '[]' THEN 1 ELSE 0 END) as stall_turns,
                      AVG(latency_ms) as avg_latency_ms,
                      SUM(input_tokens) as total_input_tokens,
                      SUM(output_tokens) as total_output_tokens
                    FROM chat_turn_journal
                    """  # noqa: E501
                ).fetchone()
            finally:
                conn.close()
            if row is None:
                return {}
            return {
                "total_turns": row[0] or 0,
                "degraded_turns": row[1] or 0,
                "aborted_turns": row[2] or 0,
                "stall_turns": row[3] or 0,
                "avg_latency_ms": int(row[4] or 0),
                "total_input_tokens": row[5] or 0,
                "total_output_tokens": row[6] or 0,
            }
        except Exception as exc:
            logger.debug("TurnJournal.query_summary failed: %s", exc)
            return {}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


_JSON_COLS = ("transport_warnings_json", "tool_summary_json")


def _row_to_dict(row: tuple, cols: list[str]) -> dict[str, Any]:
    """Convert a SQLite row tuple to a dict using the supplied column list.

    Columns named in ``_JSON_COLS`` are JSON-decoded (empty list on error).
    """
    d = dict(zip(cols, row))
    for key in _JSON_COLS:
        if key in d and isinstance(d[key], str):
            try:
                d[key] = json.loads(d[key])
            except json.JSONDecodeError:
                d[key] = []
    return d
