"""Durable checkpoints for narrow, restorable local state mutations."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.config import get_state_dir


_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BYTES_MARKER = "__secondbrain_sqlite_bytes_b64__"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _checkpoint_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"scp_{stamp}_{uuid4().hex[:10]}"


class StateCheckpointError(RuntimeError):
    """Base error for local-state checkpoint operations."""


class SQLiteRowTarget(BaseModel):
    """One SQLite row selected by table and key columns."""

    db_path: str
    table: str
    key: dict[str, Any]


class SQLiteRowSnapshot(BaseModel):
    """Captured state for one SQLite row."""

    db_path: str
    table: str
    key: dict[str, Any]
    existed: bool
    columns: list[str] = Field(default_factory=list)
    values: dict[str, Any] = Field(default_factory=dict)


class SQLiteTableTarget(BaseModel):
    """One SQLite table selected for full-table checkpointing.

    Restore semantics are intentionally narrow: rows are matched only by the
    declared key columns. When key columns are omitted, the table's SQLite
    primary key is used.
    """

    db_path: str
    table: str
    key_columns: list[str] | None = None


class SQLiteTableRowSnapshot(BaseModel):
    """Captured state for one row inside a SQLite table snapshot."""

    key: dict[str, Any]
    values: dict[str, Any]


class SQLiteTableSnapshot(BaseModel):
    """Captured state for a full SQLite table keyed by stable columns."""

    db_path: str
    table: str
    key_columns: list[str]
    columns: list[str] = Field(default_factory=list)
    rows: list[SQLiteTableRowSnapshot] = Field(default_factory=list)


class StateCheckpointManifest(BaseModel):
    """JSON manifest for non-file local state."""

    version: int = 1
    checkpoint_id: str
    label: str = ""
    created_at: str = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)
    sqlite_rows: list[SQLiteRowSnapshot] = Field(default_factory=list)
    sqlite_tables: list[SQLiteTableSnapshot] = Field(default_factory=list)


class SQLiteRowDiffEntry(BaseModel):
    """Diff state for one SQLite row relative to a checkpoint."""

    db_path: str
    table: str
    key: dict[str, Any]
    status: str
    reason: str = ""


class SQLiteTableDiffEntry(BaseModel):
    """Diff state for one SQLite table relative to a checkpoint."""

    db_path: str
    table: str
    key_columns: list[str]
    status: str
    summary: dict[str, int]
    reason: str = ""


class StateCheckpointDiff(BaseModel):
    """Current local-state diff against a checkpoint."""

    checkpoint_id: str
    sqlite_rows: list[SQLiteRowDiffEntry] = Field(default_factory=list)
    sqlite_tables: list[SQLiteTableDiffEntry] = Field(default_factory=list)
    summary: dict[str, int]

    @property
    def changed(self) -> bool:
        return any(row.status != "unchanged" for row in self.sqlite_rows) or any(
            table.status != "unchanged" for table in self.sqlite_tables
        )


class StateCheckpointRewindResult(BaseModel):
    """Result of restoring non-file local state from a checkpoint."""

    checkpoint_id: str
    restored_rows: list[dict[str, Any]] = Field(default_factory=list)
    deleted_rows: list[dict[str, Any]] = Field(default_factory=list)
    restored_tables: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    trace_id: str | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


class StateCheckpointManager:
    """Create, diff, list, and rewind narrow SQLite state checkpoints.

    Supported scopes are explicit rows and full tables keyed by a primary key or
    supplied key columns. Arbitrary predicates and whole-database rewind are
    intentionally out of scope.
    """

    def __init__(self, state_dir: Path | str | None = None) -> None:
        self.state_dir = Path(state_dir or get_state_dir()).expanduser().resolve()
        self.storage_root = self.state_dir / "background_sessions" / "state_checkpoints"

    def create_sqlite_row_checkpoint(
        self,
        targets: Iterable[SQLiteRowTarget | Mapping[str, Any]],
        *,
        label: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> StateCheckpointManifest:
        selected = [self._coerce_target(target) for target in targets]
        if not selected:
            raise StateCheckpointError("Cannot create a state checkpoint without targets.")
        self._ensure_storage()
        snapshots = [self._snapshot_sqlite_row(target) for target in selected]
        manifest = StateCheckpointManifest(
            checkpoint_id=_checkpoint_id(),
            label=label,
            metadata=dict(metadata or {}),
            sqlite_rows=snapshots,
        )
        self._write_manifest(manifest)
        return manifest

    def create_sqlite_table_checkpoint(
        self,
        targets: Iterable[SQLiteTableTarget | Mapping[str, Any]],
        *,
        label: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> StateCheckpointManifest:
        selected = [self._coerce_table_target(target) for target in targets]
        if not selected:
            raise StateCheckpointError("Cannot create a state checkpoint without targets.")
        self._ensure_storage()
        snapshots = [self._snapshot_sqlite_table(target) for target in selected]
        manifest = StateCheckpointManifest(
            checkpoint_id=_checkpoint_id(),
            label=label,
            metadata=dict(metadata or {}),
            sqlite_tables=snapshots,
        )
        self._write_manifest(manifest)
        return manifest

    def list_checkpoints(self, *, limit: int | None = None) -> list[StateCheckpointManifest]:
        manifest_dir = self._manifest_dir()
        if not manifest_dir.exists():
            return []
        rows = [self._load_manifest_path(path) for path in sorted(manifest_dir.glob("*.json"))]
        rows.sort(key=lambda row: row.created_at, reverse=True)
        return rows[: max(0, int(limit))] if limit is not None else rows

    def get_checkpoint(self, checkpoint_id: str) -> StateCheckpointManifest:
        path = self._manifest_path(checkpoint_id)
        if not path.is_file():
            raise StateCheckpointError(f"State checkpoint not found: {checkpoint_id}")
        return self._load_manifest_path(path)

    def diff_against_checkpoint(self, checkpoint_id: str) -> StateCheckpointDiff:
        manifest = self.get_checkpoint(checkpoint_id)
        entries = [self._diff_sqlite_row(row) for row in manifest.sqlite_rows]
        table_entries = [self._diff_sqlite_table(table) for table in manifest.sqlite_tables]
        summary = {status: 0 for status in ("added", "modified", "deleted", "unchanged")}
        for entry in entries:
            summary[entry.status] = summary.get(entry.status, 0) + 1
        for entry in table_entries:
            for status, count in entry.summary.items():
                summary[status] = summary.get(status, 0) + count
        return StateCheckpointDiff(
            checkpoint_id=manifest.checkpoint_id,
            sqlite_rows=entries,
            sqlite_tables=table_entries,
            summary=summary,
        )

    def rewind(
        self,
        checkpoint_id: str,
        *,
        record_trace: bool = True,
    ) -> StateCheckpointRewindResult:
        manifest = self.get_checkpoint(checkpoint_id)
        result = StateCheckpointRewindResult(checkpoint_id=checkpoint_id)
        for snapshot in manifest.sqlite_rows:
            try:
                self._restore_sqlite_row(snapshot, result)
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"{snapshot.db_path}:{snapshot.table}:{snapshot.key}: {exc}")
        for snapshot in manifest.sqlite_tables:
            try:
                self._restore_sqlite_table(snapshot, result)
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"{snapshot.db_path}:{snapshot.table}: {exc}")
        if record_trace:
            result.trace_id = self._record_rewind_trace(manifest, result)
        return result

    def _snapshot_sqlite_row(self, target: SQLiteRowTarget) -> SQLiteRowSnapshot:
        db_path = self._resolve_db_path(target.db_path)
        if not db_path.is_file():
            raise StateCheckpointError(f"SQLite database not found: {db_path}")
        table = _sql_identifier(target.table)
        key = _normalized_key(target.key)
        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            columns = _table_columns(conn, table)
            _validate_key_columns(key, columns)
            row = conn.execute(
                f"SELECT * FROM {_quote_identifier(table)} WHERE {_where_clause(key)} LIMIT 2",
                tuple(key.values()),
            ).fetchall()
        if len(row) > 1:
            raise StateCheckpointError(f"SQLite checkpoint target matched multiple rows: {table}")
        if not row:
            return SQLiteRowSnapshot(
                db_path=str(db_path),
                table=table,
                key={name: _json_value(value) for name, value in key.items()},
                existed=False,
                columns=columns,
            )
        values = {column: _json_value(row[0][column]) for column in columns}
        return SQLiteRowSnapshot(
            db_path=str(db_path),
            table=table,
            key={name: _json_value(value) for name, value in key.items()},
            existed=True,
            columns=columns,
            values=values,
        )

    def _snapshot_sqlite_table(self, target: SQLiteTableTarget) -> SQLiteTableSnapshot:
        db_path = self._resolve_db_path(target.db_path)
        if not db_path.is_file():
            raise StateCheckpointError(f"SQLite database not found: {db_path}")
        table = _sql_identifier(target.table)
        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            columns = _table_columns(conn, table)
            key_columns = _resolve_table_key_columns(conn, table, target.key_columns, columns)
            rows = conn.execute(
                f"SELECT * FROM {_quote_identifier(table)} ORDER BY {_order_by_clause(key_columns)}"
            ).fetchall()
        snapshots = [
            _table_row_snapshot(row, columns=columns, key_columns=key_columns) for row in rows
        ]
        _validate_unique_table_snapshot_keys(snapshots, key_columns, table=table)
        return SQLiteTableSnapshot(
            db_path=str(db_path),
            table=table,
            key_columns=key_columns,
            columns=columns,
            rows=snapshots,
        )

    def _diff_sqlite_row(self, snapshot: SQLiteRowSnapshot) -> SQLiteRowDiffEntry:
        try:
            current = self._snapshot_sqlite_row(
                SQLiteRowTarget(db_path=snapshot.db_path, table=snapshot.table, key=snapshot.key)
            )
        except Exception as exc:  # noqa: BLE001
            return SQLiteRowDiffEntry(
                db_path=snapshot.db_path,
                table=snapshot.table,
                key=snapshot.key,
                status="modified",
                reason=f"unable to inspect current row: {exc}",
            )
        if not snapshot.existed and current.existed:
            return SQLiteRowDiffEntry(
                db_path=snapshot.db_path,
                table=snapshot.table,
                key=snapshot.key,
                status="added",
                reason="row did not exist at checkpoint",
            )
        if snapshot.existed and not current.existed:
            return SQLiteRowDiffEntry(
                db_path=snapshot.db_path,
                table=snapshot.table,
                key=snapshot.key,
                status="deleted",
                reason="row missing",
            )
        if not snapshot.existed and not current.existed:
            return SQLiteRowDiffEntry(
                db_path=snapshot.db_path,
                table=snapshot.table,
                key=snapshot.key,
                status="unchanged",
            )
        if snapshot.values != current.values:
            return SQLiteRowDiffEntry(
                db_path=snapshot.db_path,
                table=snapshot.table,
                key=snapshot.key,
                status="modified",
                reason="row values changed",
            )
        return SQLiteRowDiffEntry(
            db_path=snapshot.db_path,
            table=snapshot.table,
            key=snapshot.key,
            status="unchanged",
        )

    def _diff_sqlite_table(self, snapshot: SQLiteTableSnapshot) -> SQLiteTableDiffEntry:
        base_summary = {status: 0 for status in ("added", "modified", "deleted", "unchanged")}
        try:
            current = self._snapshot_sqlite_table(
                SQLiteTableTarget(
                    db_path=snapshot.db_path,
                    table=snapshot.table,
                    key_columns=snapshot.key_columns,
                )
            )
        except Exception as exc:  # noqa: BLE001
            return SQLiteTableDiffEntry(
                db_path=snapshot.db_path,
                table=snapshot.table,
                key_columns=snapshot.key_columns,
                status="modified",
                summary={**base_summary, "modified": 1},
                reason=f"unable to inspect current table: {exc}",
            )

        expected = _table_rows_by_key(snapshot.rows, snapshot.key_columns, table=snapshot.table)
        actual = _table_rows_by_key(current.rows, current.key_columns, table=current.table)
        for key, expected_row in expected.items():
            current_row = actual.get(key)
            if current_row is None:
                base_summary["deleted"] += 1
            elif expected_row.values != current_row.values:
                base_summary["modified"] += 1
            else:
                base_summary["unchanged"] += 1
        for key in actual:
            if key not in expected:
                base_summary["added"] += 1
        changed = any(base_summary[status] for status in ("added", "modified", "deleted"))
        return SQLiteTableDiffEntry(
            db_path=snapshot.db_path,
            table=snapshot.table,
            key_columns=snapshot.key_columns,
            status="modified" if changed else "unchanged",
            summary=base_summary,
        )

    def _restore_sqlite_row(
        self,
        snapshot: SQLiteRowSnapshot,
        result: StateCheckpointRewindResult,
    ) -> None:
        db_path = self._resolve_db_path(snapshot.db_path)
        if not db_path.is_file():
            raise StateCheckpointError(f"SQLite database not found: {db_path}")
        table = _sql_identifier(snapshot.table)
        key = _normalized_key(snapshot.key)
        with sqlite3.connect(str(db_path)) as conn:
            columns = _table_columns(conn, table)
            _validate_key_columns(key, columns)
            if not snapshot.existed:
                conn.execute(
                    f"DELETE FROM {_quote_identifier(table)} WHERE {_where_clause(key)}",
                    tuple(key.values()),
                )
                result.deleted_rows.append(
                    {"db_path": str(db_path), "table": table, "key": snapshot.key}
                )
                return

            _validate_snapshot_columns(snapshot.columns, columns)
            _restore_sqlite_values(
                conn,
                table=table,
                key=key,
                columns=snapshot.columns,
                values=snapshot.values,
            )
            result.restored_rows.append(
                {"db_path": str(db_path), "table": table, "key": snapshot.key}
            )

    def _restore_sqlite_table(
        self,
        snapshot: SQLiteTableSnapshot,
        result: StateCheckpointRewindResult,
    ) -> None:
        db_path = self._resolve_db_path(snapshot.db_path)
        if not db_path.is_file():
            raise StateCheckpointError(f"SQLite database not found: {db_path}")
        table = _sql_identifier(snapshot.table)
        key_columns = [_sql_identifier(column) for column in snapshot.key_columns]
        snapshot_rows = _table_rows_by_key(snapshot.rows, key_columns, table=table)
        with sqlite3.connect(str(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            columns = _table_columns(conn, table)
            _validate_key_column_names(key_columns, columns)
            _validate_snapshot_columns(snapshot.columns, columns)
            current_rows = conn.execute(
                f"SELECT * FROM {_quote_identifier(table)} ORDER BY {_order_by_clause(key_columns)}"
            ).fetchall()
            current_snapshots = [
                _table_row_snapshot(row, columns=columns, key_columns=key_columns)
                for row in current_rows
            ]
            current_by_key = _table_rows_by_key(current_snapshots, key_columns, table=table)

            deleted_count = 0
            for key_token, current_row in current_by_key.items():
                if key_token in snapshot_rows:
                    continue
                key = _normalized_key(current_row.key)
                conn.execute(
                    f"DELETE FROM {_quote_identifier(table)} WHERE {_where_clause(key)}",
                    tuple(key.values()),
                )
                deleted_count += 1
                result.deleted_rows.append(
                    {"db_path": str(db_path), "table": table, "key": current_row.key}
                )

            restored_count = 0
            for snapshot_row in snapshot.rows:
                key = _normalized_key(snapshot_row.key)
                _restore_sqlite_values(
                    conn,
                    table=table,
                    key=key,
                    columns=snapshot.columns,
                    values=snapshot_row.values,
                )
                restored_count += 1
                result.restored_rows.append(
                    {"db_path": str(db_path), "table": table, "key": snapshot_row.key}
                )

        result.restored_tables.append(
            {
                "db_path": str(db_path),
                "table": table,
                "key_columns": key_columns,
                "restored_rows": restored_count,
                "deleted_rows": deleted_count,
            }
        )

    def _record_rewind_trace(
        self,
        manifest: StateCheckpointManifest,
        result: StateCheckpointRewindResult,
    ) -> str:
        from brain.agent_harness import (
            AgentRunStatus,
            AgentRunTraceEvent,
            AgentRunTraceStore,
            AgentRunnerKind,
            Checkpoint,
            CheckpointType,
            TaskRun,
        )

        payload = result.model_dump(mode="json", exclude={"trace_id"})
        checkpoint = Checkpoint(
            checkpoint_id=manifest.checkpoint_id,
            run_id="pending",
            checkpoint_type=CheckpointType.RECOVERY,
            summary=f"Rewind state checkpoint {manifest.checkpoint_id}",
            state=payload,
            metadata={"source": "StateCheckpointManager.rewind"},
        )
        task_run = TaskRun(
            goal=f"Rewind state checkpoint {manifest.checkpoint_id}",
            session_id=manifest.checkpoint_id,
            runner_kind=AgentRunnerKind.TASK,
            status=AgentRunStatus.COMPLETED if result.ok else AgentRunStatus.FAILED,
            cwd=str(Path.cwd()),
            metadata={"operator_command": "agent.state_rewind"},
        )
        checkpoint.run_id = task_run.run_id
        task_run.checkpoints.append(checkpoint)
        trace = AgentRunTraceStore(self.state_dir).create(
            task_run=task_run,
            checkpoints=[checkpoint],
            events=[
                AgentRunTraceEvent(
                    event_type="agent.state_rewind",
                    status="completed" if result.ok else "failed",
                    summary=f"Rewind state checkpoint {manifest.checkpoint_id}",
                    payload=payload,
                    session_id=manifest.checkpoint_id,
                    checkpoint_id=manifest.checkpoint_id,
                )
            ],
            metadata={"source": "StateCheckpointManager"},
        )
        return trace.trace_id

    def _coerce_target(self, target: SQLiteRowTarget | Mapping[str, Any]) -> SQLiteRowTarget:
        return (
            target
            if isinstance(target, SQLiteRowTarget)
            else SQLiteRowTarget.model_validate(target)
        )

    def _coerce_table_target(
        self, target: SQLiteTableTarget | Mapping[str, Any]
    ) -> SQLiteTableTarget:
        return (
            target
            if isinstance(target, SQLiteTableTarget)
            else SQLiteTableTarget.model_validate(target)
        )

    def _resolve_db_path(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        return path.resolve(strict=False)

    def _ensure_storage(self) -> None:
        self._manifest_dir().mkdir(parents=True, exist_ok=True)

    def _manifest_dir(self) -> Path:
        return self.storage_root / "manifests"

    def _manifest_path(self, checkpoint_id: str) -> Path:
        return self._manifest_dir() / f"{checkpoint_id}.json"

    def _write_manifest(self, manifest: StateCheckpointManifest) -> None:
        self._ensure_storage()
        path = self._manifest_path(manifest.checkpoint_id)
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp_path.replace(path)

    def _load_manifest_path(self, path: Path) -> StateCheckpointManifest:
        return StateCheckpointManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _sql_identifier(value: str) -> str:
    cleaned = str(value).strip()
    if not _IDENTIFIER_RE.match(cleaned):
        raise StateCheckpointError(f"Unsafe SQLite identifier: {value!r}")
    return cleaned


def _quote_identifier(value: str) -> str:
    return f'"{_sql_identifier(value)}"'


def _normalized_key(key: Mapping[str, Any]) -> dict[str, Any]:
    if not key:
        raise StateCheckpointError("SQLite row checkpoint keys must not be empty.")
    return {_sql_identifier(name): _sqlite_value(value) for name, value in key.items()}


def _validate_key_columns(key: Mapping[str, Any], columns: Iterable[str]) -> None:
    available = set(columns)
    missing = [name for name in key if name not in available]
    if missing:
        raise StateCheckpointError(f"SQLite key column not found: {', '.join(missing)}")


def _validate_key_column_names(key_columns: Iterable[str], columns: Iterable[str]) -> None:
    available = set(columns)
    normalized = [_sql_identifier(column) for column in key_columns]
    if not normalized:
        raise StateCheckpointError("SQLite table checkpoint key columns must not be empty.")
    missing = [name for name in normalized if name not in available]
    if missing:
        raise StateCheckpointError(f"SQLite key column not found: {', '.join(missing)}")


def _validate_snapshot_columns(
    snapshot_columns: Iterable[str], table_columns: Iterable[str]
) -> None:
    missing = [column for column in snapshot_columns if column not in table_columns]
    if missing:
        raise StateCheckpointError(
            f"SQLite table schema changed; missing columns: {', '.join(missing)}"
        )


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f"PRAGMA table_info({_quote_identifier(table)})").fetchall()
    columns = [str(row[1]) for row in rows]
    if not columns:
        raise StateCheckpointError(f"SQLite table not found: {table}")
    return columns


def _resolve_table_key_columns(
    conn: sqlite3.Connection,
    table: str,
    key_columns: Iterable[str] | None,
    columns: Iterable[str],
) -> list[str]:
    if key_columns is not None:
        selected = [_sql_identifier(column) for column in key_columns]
        _validate_key_column_names(selected, columns)
        return selected
    rows = conn.execute(f"PRAGMA table_info({_quote_identifier(table)})").fetchall()
    selected = [str(row[1]) for row in sorted(rows, key=lambda row: int(row[5])) if int(row[5])]
    if not selected:
        raise StateCheckpointError(
            "SQLite table checkpoint requires a primary key or supplied key_columns."
        )
    _validate_key_column_names(selected, columns)
    return selected


def _where_clause(key: Mapping[str, Any]) -> str:
    return " AND ".join(f"{_quote_identifier(name)} = ?" for name in key)


def _order_by_clause(key_columns: Iterable[str]) -> str:
    return ", ".join(_quote_identifier(column) for column in key_columns)


def _table_row_snapshot(
    row: sqlite3.Row,
    *,
    columns: Iterable[str],
    key_columns: Iterable[str],
) -> SQLiteTableRowSnapshot:
    key: dict[str, Any] = {}
    for column in key_columns:
        value = row[column]
        if value is None:
            raise StateCheckpointError(
                f"SQLite table checkpoint key column contains NULL: {column}"
            )
        key[column] = _json_value(value)
    values = {column: _json_value(row[column]) for column in columns}
    return SQLiteTableRowSnapshot(key=key, values=values)


def _table_rows_by_key(
    rows: Iterable[SQLiteTableRowSnapshot],
    key_columns: Iterable[str],
    *,
    table: str,
) -> dict[tuple[str, ...], SQLiteTableRowSnapshot]:
    keyed: dict[tuple[str, ...], SQLiteTableRowSnapshot] = {}
    for row in rows:
        token = _key_token(row.key, key_columns)
        if token in keyed:
            raise StateCheckpointError(
                f"SQLite table checkpoint key matched multiple rows: {table}"
            )
        keyed[token] = row
    return keyed


def _validate_unique_table_snapshot_keys(
    rows: Iterable[SQLiteTableRowSnapshot],
    key_columns: Iterable[str],
    *,
    table: str,
) -> None:
    _table_rows_by_key(rows, key_columns, table=table)


def _key_token(key: Mapping[str, Any], key_columns: Iterable[str]) -> tuple[str, ...]:
    normalized = {
        _sql_identifier(name): _json_value(_sqlite_value(value)) for name, value in key.items()
    }
    token: list[str] = []
    for column in key_columns:
        name = _sql_identifier(column)
        if name not in normalized:
            raise StateCheckpointError(f"SQLite key column missing from snapshot: {name}")
        token.append(json.dumps(normalized[name], sort_keys=True, separators=(",", ":")))
    return tuple(token)


def _restore_sqlite_values(
    conn: sqlite3.Connection,
    *,
    table: str,
    key: Mapping[str, Any],
    columns: Iterable[str],
    values: Mapping[str, Any],
) -> None:
    selected_columns = list(columns)
    sqlite_values = {column: _sqlite_value(values.get(column)) for column in selected_columns}
    exists = conn.execute(
        f"SELECT 1 FROM {_quote_identifier(table)} WHERE {_where_clause(key)} LIMIT 1",
        tuple(key.values()),
    ).fetchone()
    if exists is None:
        insert_columns = [_quote_identifier(column) for column in selected_columns]
        placeholders = ", ".join("?" for _ in selected_columns)
        conn.execute(
            f"INSERT INTO {_quote_identifier(table)} ({', '.join(insert_columns)}) "
            f"VALUES ({placeholders})",
            tuple(sqlite_values[column] for column in selected_columns),
        )
        return
    update_columns = [column for column in selected_columns if column not in key]
    if not update_columns:
        return
    set_clause = ", ".join(f"{_quote_identifier(column)} = ?" for column in update_columns)
    params = tuple(sqlite_values[column] for column in update_columns) + tuple(key.values())
    conn.execute(
        f"UPDATE {_quote_identifier(table)} SET {set_clause} WHERE {_where_clause(key)}",
        params,
    )


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return {_BYTES_MARKER: base64.b64encode(value).decode("ascii")}
    return value


def _sqlite_value(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {_BYTES_MARKER}:
        return base64.b64decode(str(value[_BYTES_MARKER]).encode("ascii"))
    return value
