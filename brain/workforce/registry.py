"""Workforce registry for committed + overlay workforce specs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from brain.config import Settings, get_repo_root, get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection
from brain.workforce.models import (
    ParsedWorkforce,
    WorkforceLintResult,
    lint_workforce_file,
    load_workforce_file,
)


class WorkforceRegistry:
    """Load workforce specs from repo and user overlay paths."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        workforce_paths: list[str] | None = None,
        workforce_overlay_paths: list[str] | None = None,
        db_path: Path | None = None,
        cache_enabled: bool = True,
    ) -> None:
        self.settings = settings or get_settings()
        self.db_path = resolve_db_path(
            db_path or self.settings.paths.work_db_path, StateDatabase.WORK
        )
        self._workforce_paths = workforce_paths or ["ops/workforces"]
        self._overlay_paths = workforce_overlay_paths or ["~/.secondbrain/workforces"]
        self._cache_enabled = cache_enabled
        self._cache: dict[str, ParsedWorkforce] = {}
        self._path_cache: dict[str, tuple[float, str, ParsedWorkforce]] = {}
        self._last_errors: list[str] = []
        self._repo_root = get_repo_root().resolve()
        self.refresh_cache()

    @property
    def errors(self) -> list[str]:
        return list(self._last_errors)

    def list_workforces(self, *, include_disabled: bool = False) -> list[ParsedWorkforce]:
        enabled_map = self._enabled_map()
        rows = sorted(self._cache.values(), key=lambda row: row.spec.id)
        if include_disabled:
            return rows
        return [row for row in rows if enabled_map.get(row.spec.id, True)]

    def get_workforce(
        self, workforce_id: str, *, include_disabled: bool = False
    ) -> ParsedWorkforce | None:
        row = self._cache.get(str(workforce_id).strip())
        if row is None:
            return None
        if include_disabled:
            return row
        if not self._enabled_map().get(row.spec.id, True):
            return None
        return row

    def lint_workforce(self, file_path: str | Path) -> WorkforceLintResult:
        return lint_workforce_file(Path(file_path), settings=self.settings)

    def refresh_cache(self) -> list[str]:
        errors: list[str] = []
        parsed_by_id: dict[str, ParsedWorkforce] = {}

        committed_files = self._discover_files(self._workforce_paths)
        overlay_files = self._discover_files(self._overlay_paths)

        for path in committed_files + overlay_files:
            try:
                parsed = self._load_cached(path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{path}: {exc}")
                continue
            parsed_by_id[parsed.spec.id] = parsed
            self._sync_workforce_record(parsed, path)

        self._cache = parsed_by_id
        self._last_errors = errors
        return errors

    def set_enabled(self, workforce_id: str, enabled: bool) -> bool:
        workforce_id = str(workforce_id).strip()
        if not workforce_id:
            return False
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workforce_specs (
                    workforce_id, version, sha256, source_path, parsed_json, enabled,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                ON CONFLICT(workforce_id) DO UPDATE SET
                    enabled=excluded.enabled,
                    updated_at=datetime('now')
                """,
                (workforce_id, "0.0.0", "", "", "{}", 1 if enabled else 0),
            )
        return True

    def is_enabled(self, workforce_id: str) -> bool:
        return self._enabled_map().get(str(workforce_id).strip(), True)

    def _load_cached(self, path: Path) -> ParsedWorkforce:
        path = path.resolve()
        mtime = path.stat().st_mtime
        key = str(path)
        if self._cache_enabled:
            cached = self._path_cache.get(key)
            if cached is not None and cached[0] == mtime:
                return cached[2]
        parsed = load_workforce_file(path)
        sha = self._sha256(path.read_text(encoding="utf-8"))
        self._path_cache[key] = (mtime, sha, parsed)
        return parsed

    def _sync_workforce_record(self, parsed: ParsedWorkforce, source_path: Path) -> None:
        raw_json = json.dumps(parsed.raw_payload, sort_keys=True, ensure_ascii=True)
        sha256 = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO workforce_specs (
                    workforce_id, version, sha256, source_path, parsed_json, enabled,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 1, datetime('now'), datetime('now'))
                ON CONFLICT(workforce_id) DO UPDATE SET
                    version=excluded.version,
                    sha256=excluded.sha256,
                    source_path=excluded.source_path,
                    parsed_json=excluded.parsed_json,
                    updated_at=datetime('now')
                """,
                (parsed.spec.id, parsed.spec.version, sha256, str(source_path), raw_json),
            )

    def _enabled_map(self) -> dict[str, bool]:
        out: dict[str, bool] = {}
        with get_connection(self.db_path) as conn:
            rows = conn.execute("SELECT workforce_id, enabled FROM workforce_specs").fetchall()
        for row in rows:
            out[str(row[0])] = bool(int(row[1] or 0))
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


__all__ = ["WorkforceRegistry"]
