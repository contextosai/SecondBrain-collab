"""Canonical runtime observation envelopes shared across chat and serve surfaces."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection, get_write_queue

_SCHEMA_LOCKS: dict[Path, threading.Lock] = {}
_SCHEMA_LOCKS_GUARD = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _schema_lock(db_path: Path) -> threading.Lock:
    key = Path(db_path).resolve()
    with _SCHEMA_LOCKS_GUARD:
        lock = _SCHEMA_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _SCHEMA_LOCKS[key] = lock
        return lock


def _safe_json_loads(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _safe_json_dumps(raw: Any) -> str:
    return json.dumps(raw if raw is not None else {}, ensure_ascii=True)


def _coerce_int(raw: Any) -> int | None:
    try:
        if raw is None or raw == "":
            return None
        return int(raw)
    except (TypeError, ValueError):
        return None


@dataclass(slots=True)
class ObservationEnvelope:
    occurred_at: str = field(default_factory=_utc_now)
    surface: str = ""
    event_type: str = ""
    status: str = "ok"
    session_id: str = ""
    turn_id: str = ""
    trace_id: str = ""
    parent_trace_id: str = ""
    run_id: str = ""
    agent_id: str = ""
    provider: str = ""
    model: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    refs: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["payload_json"] = json.dumps(payload.pop("payload"), ensure_ascii=True)
        payload["metrics_json"] = json.dumps(payload.pop("metrics"), ensure_ascii=True)
        payload["refs_json"] = json.dumps(payload.pop("refs"), ensure_ascii=True)
        return payload


class RuntimeObservationStore:
    """Append-only observation envelopes in the runtime database."""

    def __init__(self, path: str | Path | Any) -> None:
        candidate = getattr(path, "db_path", path)
        self.db_path = resolve_db_path(candidate, StateDatabase.RUNTIME)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        sql_path = (
            Path(__file__).resolve().parent.parent
            / "db"
            / "migrations"
            / "runtime"
            / "008_observation_envelopes.sql"
        )
        if not sql_path.exists():
            return
        ddl = sql_path.read_text(encoding="utf-8")
        with _schema_lock(self.db_path):
            with get_connection(self.db_path) as conn:
                conn.executescript(ddl)
                conn.commit()

    def has_observations(self) -> bool:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT 1 FROM observation_envelopes ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return row is not None

    def emit(self, envelope: ObservationEnvelope) -> int:
        row = envelope.to_row()
        row_id = get_write_queue(self.db_path).execute_sync(
            """
            INSERT INTO observation_envelopes (
                occurred_at, surface, event_type, status,
                session_id, turn_id, trace_id, parent_trace_id, run_id,
                agent_id, provider, model, payload_json, metrics_json, refs_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["occurred_at"],
                row["surface"],
                row["event_type"],
                row["status"],
                row["session_id"],
                row["turn_id"],
                row["trace_id"],
                row["parent_trace_id"],
                row["run_id"],
                row["agent_id"],
                row["provider"],
                row["model"],
                row["payload_json"],
                row["metrics_json"],
                row["refs_json"],
            ),
        )
        return int(row_id or 0)

    def emit_event(
        self,
        *,
        surface: str,
        event_type: str,
        status: str = "ok",
        session_id: str = "",
        turn_id: str = "",
        trace_id: str = "",
        parent_trace_id: str = "",
        run_id: str = "",
        agent_id: str = "",
        provider: str = "",
        model: str = "",
        payload: dict[str, Any] | None = None,
        metrics: dict[str, Any] | None = None,
        refs: dict[str, Any] | None = None,
        occurred_at: str | None = None,
    ) -> int:
        return self.emit(
            ObservationEnvelope(
                occurred_at=occurred_at or _utc_now(),
                surface=surface,
                event_type=event_type,
                status=status,
                session_id=session_id,
                turn_id=turn_id,
                trace_id=trace_id,
                parent_trace_id=parent_trace_id,
                run_id=run_id,
                agent_id=agent_id,
                provider=provider,
                model=model,
                payload=dict(payload or {}),
                metrics=dict(metrics or {}),
                refs=dict(refs or {}),
            )
        )

    def list_recent(
        self,
        *,
        limit: int = 100,
        surface: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        event_type: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if surface:
            clauses.append("surface = ?")
            params.append(surface)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if turn_id:
            clauses.append("turn_id = ?")
            params.append(turn_id)
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT *
                FROM observation_envelopes
                {where}
                ORDER BY occurred_at DESC, id DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        payloads: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["payload"] = _safe_json_loads(item.pop("payload_json", "{}"))
            item["metrics"] = _safe_json_loads(item.pop("metrics_json", "{}"))
            item["refs"] = _safe_json_loads(item.pop("refs_json", "{}"))
            payloads.append(item)
        return payloads

    def list_events(
        self,
        *,
        limit: int = 25,
        event_type: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        trace_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._list_runtime_events_from_observations(
            limit=limit,
            event_type=event_type,
            session_id=session_id,
            status=status,
            trace_id=trace_id,
        )

    def list_tool_calls(
        self,
        *,
        limit: int = 50,
        session_id: str | None = None,
        trace_id: str | None = None,
        tool_name: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._list_logical_tool_calls_from_observations(
            limit=limit,
            session_id=session_id,
            trace_id=trace_id,
            tool_name=tool_name,
            status=status,
        )

    def list_event_trace_ids(
        self,
        *,
        limit: int = 200,
        event_type: str | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._list_event_trace_ids_from_observations(
            limit=limit,
            event_type=event_type,
            session_id=session_id,
        )

    def list_tool_call_trace_ids(
        self,
        *,
        limit: int = 200,
        session_id: str | None = None,
        tool_name: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._list_tool_call_trace_ids_from_observations(
            limit=limit,
            session_id=session_id,
            tool_name=tool_name,
        )

    def trace_coverage(self, *, limit_event_types: int = 25) -> dict[str, Any]:
        observation_payload = self._trace_coverage_from_observations(
            limit_event_types=limit_event_types
        )
        assert observation_payload is not None
        return observation_payload

    def provider_health_snapshot(
        self,
        *,
        since_hours: int,
        providers: list[str],
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
        provider_set = {
            str(name or "").strip().lower() for name in providers if str(name or "").strip()
        }
        stats: dict[str, dict[str, Any]] = {
            name: {"calls": 0, "errors": 0, "latencies": []} for name in provider_set
        }
        failures: list[dict[str, str]] = []
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT occurred_at, event_type, status, provider, model, payload_json, metrics_json
                FROM observation_envelopes
                WHERE occurred_at >= datetime('now', ? || ' hours')
                  AND provider != ''
                  AND event_type IN ('turn.completed', 'turn.failed', 'turn.fallback')
                ORDER BY occurred_at DESC, id DESC
                """,
                (f"-{since_hours}",),
            ).fetchall()

        for row in rows:
            item = dict(row)
            provider = str(item.get("provider") or "").strip().lower()
            if provider not in provider_set:
                continue
            payload = _safe_json_loads(item.get("payload_json"))
            metrics = _safe_json_loads(item.get("metrics_json"))
            if item.get("event_type") == "turn.completed":
                stats.setdefault(provider, {"calls": 0, "errors": 0, "latencies": []})
                stats[provider]["calls"] += 1
                latency = metrics.get("latency_ms")
                if isinstance(latency, (int, float)):
                    stats[provider]["latencies"].append(int(latency))
            elif item.get("event_type") == "turn.failed":
                stats.setdefault(provider, {"calls": 0, "errors": 0, "latencies": []})
                stats[provider]["calls"] += 1
                stats[provider]["errors"] += 1
                latency = metrics.get("latency_ms")
                if isinstance(latency, (int, float)):
                    stats[provider]["latencies"].append(int(latency))
                failures.append(
                    {
                        "created_at": str(item.get("occurred_at") or ""),
                        "provider": provider,
                        "description": str(
                            payload.get("error_message")
                            or payload.get("reason")
                            or item.get("status")
                            or "turn failed"
                        ),
                    }
                )
            elif item.get("event_type") == "turn.fallback":
                stats.setdefault(provider, {"calls": 0, "errors": 0, "latencies": []})
                stats[provider]["errors"] += 1
                failures.append(
                    {
                        "created_at": str(item.get("occurred_at") or ""),
                        "provider": provider,
                        "description": str(
                            payload.get("reason")
                            or payload.get("fallback_provider")
                            or "provider fallback"
                        ),
                    }
                )
        failures.sort(key=lambda row: row.get("created_at", ""), reverse=True)
        return stats, failures

    def _list_runtime_events_from_observations(
        self,
        *,
        limit: int,
        event_type: str | None,
        session_id: str | None,
        status: str | None,
        trace_id: str | None,
    ) -> list[dict[str, Any]]:
        clauses = ["event_type NOT LIKE 'tool.%'"]
        params: list[Any] = []
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if trace_id:
            clauses.append("trace_id = ?")
            params.append(trace_id)
        where = f"WHERE {' AND '.join(clauses)}"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT *
                FROM observation_envelopes
                {where}
                ORDER BY occurred_at DESC, id DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        payloads: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            payload = _safe_json_loads(item.get("payload_json"))
            metrics = _safe_json_loads(item.get("metrics_json"))
            refs = _safe_json_loads(item.get("refs_json"))
            metadata = {
                "surface": item.get("surface"),
                "provider": item.get("provider"),
                "model": item.get("model"),
                "turn_id": item.get("turn_id"),
                "agent_id": item.get("agent_id"),
                "metrics": metrics,
            }
            payloads.append(
                {
                    "id": int(item.get("id") or 0),
                    "event_id": f"obs:{item.get('id')}",
                    "event_type": str(item.get("event_type") or ""),
                    "session_id": str(item.get("session_id") or ""),
                    "status": str(item.get("status") or ""),
                    "trace_id": str(item.get("trace_id") or ""),
                    "latency_ms": _coerce_int(metrics.get("latency_ms")),
                    "ts": str(item.get("occurred_at") or ""),
                    "inputs_json": "",
                    "outputs_json": _safe_json_dumps(payload),
                    "artifacts_json": _safe_json_dumps(refs),
                    "metadata_json": _safe_json_dumps(metadata),
                }
            )
        return payloads

    def _list_logical_tool_calls_from_observations(
        self,
        *,
        limit: int,
        session_id: str | None,
        trace_id: str | None,
        tool_name: str | None,
        status: str | None,
    ) -> list[dict[str, Any]]:
        clauses = [
            "event_type IN ('tool.called', 'tool.completed', 'tool.failed', 'tool.recorded')"
        ]
        params: list[Any] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if trace_id:
            clauses.append("trace_id = ?")
            params.append(trace_id)
        where = f"WHERE {' AND '.join(clauses)}"
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT *
                FROM observation_envelopes
                {where}
                ORDER BY occurred_at ASC, id ASC
                """,
                tuple(params),
            ).fetchall()

        calls: dict[str, dict[str, Any]] = {}
        pending_by_name: dict[str, deque[str]] = defaultdict(deque)
        for row in rows:
            item = dict(row)
            payload = _safe_json_loads(item.get("payload_json"))
            metrics = _safe_json_loads(item.get("metrics_json"))
            name = str(payload.get("tool_name") or payload.get("name") or "").strip()
            if not name:
                continue
            explicit_call_id = str(payload.get("tool_call_id") or "").strip()
            if item.get("event_type") == "tool.called":
                call_id = explicit_call_id or f"{name}:obs:{item.get('id')}"
                pending_by_name[name].append(call_id)
                calls.setdefault(
                    call_id,
                    {
                        "id": call_id,
                        "session_id": str(item.get("session_id") or ""),
                        "tool_name": name,
                        "tool_args_json": _safe_json_dumps(payload.get("arguments") or {}),
                        "tool_result_json": _safe_json_dumps({}),
                        "status": "requested",
                        "latency_ms": None,
                        "created_at": str(item.get("occurred_at") or ""),
                        "trace_id": str(item.get("trace_id") or ""),
                        "metadata_json": _safe_json_dumps(
                            {
                                "surface": item.get("surface"),
                                "provider": item.get("provider"),
                                "model": item.get("model"),
                                "turn_id": item.get("turn_id"),
                                "tool_call_id": call_id,
                            }
                        ),
                    },
                )
                continue

            if item.get("event_type") == "tool.recorded":
                call_id = explicit_call_id or f"{name}:recorded:{item.get('id')}"
                if call_id in calls:
                    continue
                calls[call_id] = {
                    "id": call_id,
                    "session_id": str(item.get("session_id") or ""),
                    "tool_name": name,
                    "tool_args_json": _safe_json_dumps(payload.get("arguments") or {}),
                    "tool_result_json": _safe_json_dumps(payload.get("result") or {}),
                    "status": str(item.get("status") or "unknown"),
                    "latency_ms": _coerce_int(metrics.get("latency_ms")),
                    "created_at": str(item.get("occurred_at") or ""),
                    "trace_id": str(item.get("trace_id") or ""),
                    "metadata_json": _safe_json_dumps(
                        {
                            "surface": item.get("surface"),
                            "provider": item.get("provider"),
                            "model": item.get("model"),
                            "turn_id": item.get("turn_id"),
                            "tool_call_id": call_id,
                            "legacy_row_id": payload.get("legacy_row_id"),
                            "metadata": payload.get("metadata") or {},
                        }
                    ),
                }
                continue

            if explicit_call_id:
                call_id = explicit_call_id
                queue = pending_by_name.get(name)
                if queue:
                    try:
                        queue.remove(call_id)
                    except ValueError:
                        pass
            else:
                queue = pending_by_name.get(name)
                call_id = queue.popleft() if queue else f"{name}:obs:{item.get('id')}"
            entry = calls.setdefault(
                call_id,
                {
                    "id": call_id,
                    "session_id": str(item.get("session_id") or ""),
                    "tool_name": name,
                    "tool_args_json": _safe_json_dumps({}),
                    "tool_result_json": _safe_json_dumps({}),
                    "status": "requested",
                    "latency_ms": None,
                    "created_at": str(item.get("occurred_at") or ""),
                    "trace_id": str(item.get("trace_id") or ""),
                    "metadata_json": _safe_json_dumps(
                        {
                            "surface": item.get("surface"),
                            "provider": item.get("provider"),
                            "model": item.get("model"),
                            "turn_id": item.get("turn_id"),
                            "tool_call_id": call_id,
                        }
                    ),
                },
            )
            entry["status"] = "failed" if item.get("event_type") == "tool.failed" else "completed"
            entry["tool_result_json"] = _safe_json_dumps(payload.get("result") or {})
            latency_ms = _coerce_int(metrics.get("latency_ms"))
            if latency_ms is not None:
                entry["latency_ms"] = latency_ms

        filtered = list(calls.values())
        if tool_name:
            filtered = [row for row in filtered if str(row.get("tool_name") or "") == tool_name]
        if status:
            filtered = [row for row in filtered if str(row.get("status") or "") == status]
        filtered.sort(
            key=lambda item: (str(item.get("created_at") or ""), str(item.get("id") or "")),
            reverse=True,
        )
        return filtered[: max(1, int(limit))]

    def _list_event_trace_ids_from_observations(
        self,
        *,
        limit: int,
        event_type: str | None,
        session_id: str | None,
    ) -> list[dict[str, Any]]:
        clauses = [
            "trace_id IS NOT NULL",
            "trace_id != ''",
            "event_type NOT LIKE 'tool.%'",
        ]
        params: list[Any] = []
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        where = f"WHERE {' AND '.join(clauses)}"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT trace_id, COUNT(*) AS event_count, MAX(occurred_at) AS last_ts
                FROM observation_envelopes
                {where}
                GROUP BY trace_id
                ORDER BY last_ts DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def _list_tool_call_trace_ids_from_observations(
        self,
        *,
        limit: int,
        session_id: str | None,
        tool_name: str | None,
    ) -> list[dict[str, Any]]:
        calls = self._list_logical_tool_calls_from_observations(
            limit=100000,
            session_id=session_id,
            trace_id=None,
            tool_name=tool_name,
            status=None,
        )
        merged: dict[str, dict[str, Any]] = {}
        for row in calls:
            trace_key = str(row.get("trace_id") or "").strip()
            if not trace_key:
                continue
            current = merged.setdefault(
                trace_key,
                {"trace_id": trace_key, "tool_call_count": 0, "last_ts": ""},
            )
            current["tool_call_count"] += 1
            current["last_ts"] = max(
                str(current.get("last_ts") or ""),
                str(row.get("created_at") or ""),
            )
        rows = list(merged.values())
        rows.sort(
            key=lambda item: (str(item.get("last_ts") or ""), str(item.get("trace_id") or "")),
            reverse=True,
        )
        return rows[: max(1, int(limit))]

    def _trace_coverage_from_observations(
        self,
        *,
        limit_event_types: int,
    ) -> dict[str, Any] | None:
        if not self.has_observations():
            return {
                "events": {
                    "total": 0,
                    "with_trace_id": 0,
                    "without_trace_id": 0,
                    "coverage_pct": 100.0,
                    "by_event_type": [],
                },
                "tool_calls": {
                    "total": 0,
                    "with_trace_id": 0,
                    "without_trace_id": 0,
                    "coverage_pct": 100.0,
                },
            }
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            event_total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM observation_envelopes WHERE event_type NOT LIKE 'tool.%'"
                ).fetchone()[0]
                or 0
            )
            event_with_trace = int(
                conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM observation_envelopes
                    WHERE event_type NOT LIKE 'tool.%'
                      AND trace_id IS NOT NULL
                      AND trace_id != ''
                    """
                ).fetchone()[0]
                or 0
            )
            event_by_type_rows = conn.execute(
                """
                SELECT
                    event_type,
                    COUNT(*) AS total_count,
                    SUM(CASE WHEN trace_id IS NOT NULL AND trace_id != '' THEN 1 ELSE 0 END) AS with_trace_count,
                    SUM(CASE WHEN trace_id IS NULL OR trace_id = '' THEN 1 ELSE 0 END) AS without_trace_count
                FROM observation_envelopes
                WHERE event_type NOT LIKE 'tool.%'
                GROUP BY event_type
                ORDER BY total_count DESC, event_type ASC
                LIMIT ?
                """,  # noqa: E501
                (max(1, int(limit_event_types)),),
            ).fetchall()
        tool_calls = self._list_logical_tool_calls_from_observations(
            limit=100000,
            session_id=None,
            trace_id=None,
            tool_name=None,
            status=None,
        )
        tool_total = len(tool_calls)
        tool_with_trace = sum(1 for row in tool_calls if str(row.get("trace_id") or "").strip())
        event_without_trace = max(0, event_total - event_with_trace)
        tool_without_trace = max(0, tool_total - tool_with_trace)
        return {
            "events": {
                "total": event_total,
                "with_trace_id": event_with_trace,
                "without_trace_id": event_without_trace,
                "coverage_pct": round((event_with_trace / event_total) * 100, 2)
                if event_total
                else 100.0,
                "by_event_type": [dict(row) for row in event_by_type_rows],
            },
            "tool_calls": {
                "total": tool_total,
                "with_trace_id": tool_with_trace,
                "without_trace_id": tool_without_trace,
                "coverage_pct": round((tool_with_trace / tool_total) * 100, 2)
                if tool_total
                else 100.0,
            },
        }
