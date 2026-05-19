"""Persisted baselines for governed tool contract fingerprints."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.state.db import get_connection

ContractComparisonStatus = Literal["matched", "new", "mismatch", "missing"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=True, sort_keys=True)


def _json_loads(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return {}
    return decoded if isinstance(decoded, dict) else {}


@dataclass(frozen=True)
class ToolContractSnapshot:
    """Current tool contract material observed from a live registry."""

    surface: str
    tool_name: str
    contract_fingerprint: str
    contract_payload: dict[str, Any]
    safety_class: str = ""
    side_effect_level: str = ""
    source: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "tool_name": self.tool_name,
            "contract_fingerprint": self.contract_fingerprint,
            "contract_payload": self.contract_payload,
            "safety_class": self.safety_class,
            "side_effect_level": self.side_effect_level,
            "source": self.source,
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class ToolContractBaseline:
    """Operator-approved tool contract baseline persisted in runtime state."""

    surface: str
    tool_name: str
    contract_fingerprint: str
    contract_payload: dict[str, Any]
    safety_class: str
    side_effect_level: str
    source: str
    metadata: dict[str, Any]
    approved_by: str
    approved_reason: str
    approved_at: str
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "tool_name": self.tool_name,
            "contract_fingerprint": self.contract_fingerprint,
            "contract_payload": self.contract_payload,
            "safety_class": self.safety_class,
            "side_effect_level": self.side_effect_level,
            "source": self.source,
            "metadata": self.metadata,
            "approved_by": self.approved_by,
            "approved_reason": self.approved_reason,
            "approved_at": self.approved_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ToolContractComparison:
    """Current-vs-approved contract comparison for one tool."""

    surface: str
    tool_name: str
    status: ContractComparisonStatus
    current_contract_fingerprint: str = ""
    approved_contract_fingerprint: str = ""
    safety_class: str = ""
    side_effect_level: str = ""
    source: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    approved_by: str = ""
    approved_reason: str = ""
    approved_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "tool_name": self.tool_name,
            "status": self.status,
            "current_contract_fingerprint": self.current_contract_fingerprint,
            "approved_contract_fingerprint": self.approved_contract_fingerprint,
            "safety_class": self.safety_class,
            "side_effect_level": self.side_effect_level,
            "source": self.source,
            "metadata": self.metadata,
            "approved_by": self.approved_by,
            "approved_reason": self.approved_reason,
            "approved_at": self.approved_at,
        }


class ToolContractBaselineStore:
    """SQLite store for approved tool contract baselines."""

    def __init__(self, db_path: Path | str | None) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        run_migrations(self.db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME))

    def approve(
        self,
        snapshot: ToolContractSnapshot,
        *,
        approved_by: str = "local-operator",
        reason: str = "",
    ) -> ToolContractBaseline:
        """Persist or replace the approved baseline for a live tool contract."""

        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO runtime_tool_contract_baselines (
                    surface, tool_name, contract_fingerprint, contract_payload_json,
                    safety_class, side_effect_level, source, metadata_json,
                    approved_by, approved_reason, approved_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(surface, tool_name) DO UPDATE SET
                    contract_fingerprint = excluded.contract_fingerprint,
                    contract_payload_json = excluded.contract_payload_json,
                    safety_class = excluded.safety_class,
                    side_effect_level = excluded.side_effect_level,
                    source = excluded.source,
                    metadata_json = excluded.metadata_json,
                    approved_by = excluded.approved_by,
                    approved_reason = excluded.approved_reason,
                    approved_at = excluded.approved_at,
                    updated_at = excluded.updated_at
                """,
                (
                    snapshot.surface,
                    snapshot.tool_name,
                    snapshot.contract_fingerprint,
                    _json_dumps(snapshot.contract_payload),
                    snapshot.safety_class,
                    snapshot.side_effect_level,
                    snapshot.source,
                    _json_dumps(snapshot.metadata),
                    approved_by,
                    reason,
                    now,
                    now,
                    now,
                ),
            )
        baseline = self.get(snapshot.surface, snapshot.tool_name)
        if baseline is None:  # pragma: no cover - defensive guard
            raise RuntimeError(
                f"Failed to approve tool contract: {snapshot.surface}/{snapshot.tool_name}"
            )
        return baseline

    def approve_many(
        self,
        snapshots: Iterable[ToolContractSnapshot],
        *,
        approved_by: str = "local-operator",
        reason: str = "",
    ) -> list[ToolContractBaseline]:
        """Persist approved baselines for multiple live tool contracts."""

        return [
            self.approve(snapshot, approved_by=approved_by, reason=reason)
            for snapshot in sorted(snapshots, key=lambda item: (item.surface, item.tool_name))
        ]

    def get(self, surface: str, tool_name: str) -> ToolContractBaseline | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM runtime_tool_contract_baselines
                WHERE surface = ? AND tool_name = ?
                LIMIT 1
                """,
                (surface, tool_name),
            ).fetchone()
        return _baseline_from_row(row) if row is not None else None

    def list(self, *, surface: str | None = None) -> list[ToolContractBaseline]:
        query = "SELECT * FROM runtime_tool_contract_baselines"
        params: tuple[str, ...] = ()
        if surface:
            query += " WHERE surface = ?"
            params = (surface,)
        query += " ORDER BY surface ASC, tool_name ASC"
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, params).fetchall()
        return [_baseline_from_row(row) for row in rows]

    def compare(
        self,
        snapshots: Iterable[ToolContractSnapshot],
        *,
        surfaces: Iterable[str] | None = None,
    ) -> list[ToolContractComparison]:
        """Compare current snapshots against persisted approved baselines."""

        snapshot_list = sorted(snapshots, key=lambda item: (item.surface, item.tool_name))
        surface_filter = set(surfaces or []) or {snapshot.surface for snapshot in snapshot_list}
        baselines = [
            baseline
            for baseline in self.list()
            if not surface_filter or baseline.surface in surface_filter
        ]
        baseline_by_key = {
            (baseline.surface, baseline.tool_name): baseline for baseline in baselines
        }
        live_keys = {(snapshot.surface, snapshot.tool_name) for snapshot in snapshot_list}

        comparisons: list[ToolContractComparison] = []
        for snapshot in snapshot_list:
            baseline = baseline_by_key.get((snapshot.surface, snapshot.tool_name))
            if baseline is None:
                comparisons.append(_new_comparison(snapshot))
                continue
            status: ContractComparisonStatus = (
                "matched"
                if snapshot.contract_fingerprint == baseline.contract_fingerprint
                else "mismatch"
            )
            comparisons.append(_comparison_from_pair(snapshot, baseline, status=status))

        for baseline in baselines:
            if (baseline.surface, baseline.tool_name) not in live_keys:
                comparisons.append(_missing_comparison(baseline))

        return sorted(comparisons, key=lambda item: (item.surface, item.tool_name))

    def compare_one(self, snapshot: ToolContractSnapshot) -> ToolContractComparison:
        """Compare one live snapshot against its persisted approved baseline."""

        baseline = self.get(snapshot.surface, snapshot.tool_name)
        if baseline is None:
            return _new_comparison(snapshot)
        status: ContractComparisonStatus = (
            "matched"
            if snapshot.contract_fingerprint == baseline.contract_fingerprint
            else "mismatch"
        )
        return _comparison_from_pair(snapshot, baseline, status=status)


def count_comparison_statuses(
    comparisons: Iterable[ToolContractComparison],
) -> dict[str, int]:
    counts = {"matched": 0, "new": 0, "mismatch": 0, "missing": 0}
    for comparison in comparisons:
        counts[comparison.status] += 1
    return counts


def _baseline_from_row(row: sqlite3.Row) -> ToolContractBaseline:
    return ToolContractBaseline(
        surface=str(row["surface"]),
        tool_name=str(row["tool_name"]),
        contract_fingerprint=str(row["contract_fingerprint"]),
        contract_payload=_json_loads(row["contract_payload_json"]),
        safety_class=str(row["safety_class"] or ""),
        side_effect_level=str(row["side_effect_level"] or ""),
        source=str(row["source"] or ""),
        metadata=_json_loads(row["metadata_json"]),
        approved_by=str(row["approved_by"] or ""),
        approved_reason=str(row["approved_reason"] or ""),
        approved_at=str(row["approved_at"] or ""),
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
    )


def _new_comparison(snapshot: ToolContractSnapshot) -> ToolContractComparison:
    return ToolContractComparison(
        surface=snapshot.surface,
        tool_name=snapshot.tool_name,
        status="new",
        current_contract_fingerprint=snapshot.contract_fingerprint,
        safety_class=snapshot.safety_class,
        side_effect_level=snapshot.side_effect_level,
        source=snapshot.source,
        metadata=snapshot.metadata,
    )


def _comparison_from_pair(
    snapshot: ToolContractSnapshot,
    baseline: ToolContractBaseline,
    *,
    status: ContractComparisonStatus,
) -> ToolContractComparison:
    return ToolContractComparison(
        surface=snapshot.surface,
        tool_name=snapshot.tool_name,
        status=status,
        current_contract_fingerprint=snapshot.contract_fingerprint,
        approved_contract_fingerprint=baseline.contract_fingerprint,
        safety_class=snapshot.safety_class,
        side_effect_level=snapshot.side_effect_level,
        source=snapshot.source,
        metadata=snapshot.metadata,
        approved_by=baseline.approved_by,
        approved_reason=baseline.approved_reason,
        approved_at=baseline.approved_at,
    )


def _missing_comparison(baseline: ToolContractBaseline) -> ToolContractComparison:
    return ToolContractComparison(
        surface=baseline.surface,
        tool_name=baseline.tool_name,
        status="missing",
        approved_contract_fingerprint=baseline.contract_fingerprint,
        safety_class=baseline.safety_class,
        side_effect_level=baseline.side_effect_level,
        source=baseline.source,
        metadata=baseline.metadata,
        approved_by=baseline.approved_by,
        approved_reason=baseline.approved_reason,
        approved_at=baseline.approved_at,
    )
