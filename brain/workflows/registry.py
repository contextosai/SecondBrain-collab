"""Workflow registry for committed + overlay workflow specs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from brain.config import Settings, get_repo_root, get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection
from brain.workflows.spec import (
    ParsedWorkflow,
    WorkflowLintResult,
    lint_workflow_file,
    load_workflow_file,
)


class WorkflowRegistry:
    """Load workflow specs from configured paths with overlay precedence."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        workflow_paths: list[str] | None = None,
        workflow_overlay_paths: list[str] | None = None,
        db_path: Path | None = None,
        cache_enabled: bool | None = None,
    ):
        self.settings = settings or get_settings()
        self.db_path = resolve_db_path(
            db_path or self.settings.paths.work_db_path, StateDatabase.WORK
        )
        self._workflow_paths = workflow_paths or list(self.settings.workflow_paths)
        self._overlay_paths = workflow_overlay_paths or list(self.settings.workflow_overlay_paths)
        self._cache_enabled = (
            self.settings.workflow_cache_enabled if cache_enabled is None else cache_enabled
        )

        self._cache: dict[str, ParsedWorkflow] = {}
        self._path_cache: dict[str, tuple[float, str, ParsedWorkflow]] = {}
        self._last_errors: list[str] = []
        self._repo_root = get_repo_root().resolve()

        self.refresh_cache()

    @property
    def errors(self) -> list[str]:
        return list(self._last_errors)

    def list_workflows(self, *, include_disabled: bool = False) -> list[ParsedWorkflow]:
        enabled_map = self._enabled_map()
        rows = sorted(self._cache.values(), key=lambda row: row.spec.id)
        if include_disabled:
            return rows
        return [row for row in rows if enabled_map.get(row.spec.id, True)]

    def get_workflow(
        self, workflow_id: str, *, include_disabled: bool = False
    ) -> ParsedWorkflow | None:
        row = self._cache.get(str(workflow_id).strip())
        if row is None:
            return None
        if include_disabled:
            return row
        if not self._enabled_map().get(row.spec.id, True):
            return None
        return row

    def lint_workflow(self, file_path: str | Path) -> WorkflowLintResult:
        return lint_workflow_file(Path(file_path))

    def set_enabled(self, workflow_id: str, enabled: bool) -> bool:
        workflow_id = str(workflow_id).strip()
        if not workflow_id:
            return False
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workflows (
                    id, version, sha256, source_path, parsed_json, enabled, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                ON CONFLICT(id) DO UPDATE SET
                    enabled=excluded.enabled,
                    updated_at=datetime('now')
                """,
                (workflow_id, "0.0.0", "", "", "{}", 1 if enabled else 0),
            )
        return True

    def refresh_cache(self) -> list[str]:
        errors: list[str] = []
        parsed_by_id: dict[str, ParsedWorkflow] = {}

        committed_files = self._discover_files(self._workflow_paths)
        overlay_files = self._discover_files(self._overlay_paths)

        for path in committed_files + overlay_files:
            try:
                parsed = self._load_cached(path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{path}: {exc}")
                continue
            parsed_by_id[parsed.spec.id] = parsed
            self._sync_workflow_record(parsed, path)

        self._cache = parsed_by_id
        self._last_errors = errors
        return errors

    def _load_cached(self, path: Path) -> ParsedWorkflow:
        path = path.resolve()
        mtime = path.stat().st_mtime
        key = str(path)
        if self._cache_enabled:
            cached = self._path_cache.get(key)
            if cached is not None and cached[0] == mtime:
                return cached[2]

        parsed = load_workflow_file(path)
        sha = self._sha256(path.read_text(encoding="utf-8"))
        self._path_cache[key] = (mtime, sha, parsed)
        return parsed

    def _sync_workflow_record(self, parsed: ParsedWorkflow, source_path: Path) -> None:
        raw_json = json.dumps(parsed.raw_payload, sort_keys=True, ensure_ascii=True)
        sha256 = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workflows (
                    id, version, sha256, source_path, parsed_json, enabled, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 1, datetime('now'), datetime('now'))
                ON CONFLICT(id) DO UPDATE SET
                    version=excluded.version,
                    sha256=excluded.sha256,
                    source_path=excluded.source_path,
                    parsed_json=excluded.parsed_json,
                    updated_at=datetime('now')
                """,
                (
                    parsed.spec.id,
                    parsed.spec.version,
                    sha256,
                    str(source_path),
                    raw_json,
                ),
            )

    def _enabled_map(self) -> dict[str, bool]:
        out: dict[str, bool] = {}
        with get_connection(self.db_path) as conn:
            rows = conn.execute("SELECT id, enabled FROM workflows").fetchall()
        for row in rows:
            workflow_id = str(row[0])
            out[workflow_id] = bool(int(row[1] or 0))
        return out

    @staticmethod
    def _glob_files(root: Path) -> list[Path]:
        if not root.exists() or not root.is_dir():
            return []
        out: list[Path] = []
        for suffix in ("*.yaml", "*.yml", "*.json"):
            out.extend(root.rglob(suffix))
        return sorted(set(out))

    def _discover_files(self, configured_paths: list[str]) -> list[Path]:
        out: list[Path] = []
        for raw in configured_paths:
            candidate = Path(str(raw)).expanduser()
            if not candidate.is_absolute():
                repo_candidate = (self._repo_root / candidate).resolve()
                candidate = (
                    repo_candidate
                    if repo_candidate.exists()
                    else (Path.cwd() / candidate).resolve()
                )
            out.extend(self._glob_files(candidate))
        return sorted(set(out))

    @staticmethod
    def _sha256(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()


__all__ = ["WorkflowRegistry"]
