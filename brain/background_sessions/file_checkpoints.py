"""Durable file checkpoints for repo, vault, and local working files."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.config import get_repo_root, get_state_dir, get_vault_dir


CheckpointEntryKind = Literal["file", "symlink", "missing"]
CheckpointScopeKind = Literal["file", "directory", "missing"]
CheckpointDiffStatus = Literal["added", "modified", "deleted", "unchanged"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _checkpoint_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"fcp_{stamp}_{uuid4().hex[:10]}"


class FileCheckpointError(RuntimeError):
    """Base error for file-checkpoint operations."""


class FileCheckpointSafetyError(FileCheckpointError):
    """Raised when a path is outside the manager's allowed roots."""


class FileCheckpointScope(BaseModel):
    """Original path requested for a checkpoint."""

    path: str
    root_name: str
    relative_path: str
    kind: CheckpointScopeKind
    existed: bool


class FileCheckpointEntry(BaseModel):
    """One snapshotted path in a checkpoint manifest."""

    path: str
    root_name: str
    relative_path: str
    kind: CheckpointEntryKind
    existed: bool = True
    sha256: str | None = None
    size: int | None = None
    mode: int | None = None
    blob_path: str | None = None
    link_target: str | None = None


class FileCheckpointManifest(BaseModel):
    """JSON manifest for a file checkpoint."""

    version: int = 1
    checkpoint_id: str
    label: str = ""
    created_at: str = Field(default_factory=_utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)
    roots: dict[str, str] = Field(default_factory=dict)
    scopes: list[FileCheckpointScope] = Field(default_factory=list)
    entries: list[FileCheckpointEntry] = Field(default_factory=list)


class FileCheckpointDiffEntry(BaseModel):
    """Diff state for one path relative to a checkpoint."""

    path: str
    status: CheckpointDiffStatus
    reason: str = ""
    before_sha256: str | None = None
    after_sha256: str | None = None


class FileCheckpointDiff(BaseModel):
    """Current filesystem diff against a checkpoint."""

    checkpoint_id: str
    entries: list[FileCheckpointDiffEntry]
    summary: dict[str, int]

    @property
    def changed(self) -> bool:
        return any(row.status != "unchanged" for row in self.entries)


class FileCheckpointRewindResult(BaseModel):
    """Result of restoring files from a checkpoint."""

    checkpoint_id: str
    restored: list[str] = Field(default_factory=list)
    deleted: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


class FileCheckpointManager:
    """Create, diff, list, and rewind durable file checkpoints.

    The manager stores JSON manifests and copied file blobs under ``state_dir``.
    Paths are restricted to configured roots so rewind operations only touch
    files that were explicitly in scope.
    """

    def __init__(
        self,
        state_dir: Path | str | None = None,
        *,
        roots: Mapping[str, Path | str] | None = None,
        default_root: Path | str | None = None,
    ) -> None:
        self.state_dir = Path(state_dir or get_state_dir()).expanduser().resolve()
        self.storage_root = self.state_dir / "background_sessions" / "file_checkpoints"
        root_map = roots or {
            "repo": get_repo_root(),
            "vault": get_vault_dir(),
            "cwd": Path.cwd(),
        }
        self.roots = {
            str(name): Path(path).expanduser().resolve(strict=False)
            for name, path in root_map.items()
        }
        if not self.roots:
            raise FileCheckpointSafetyError("At least one checkpoint root is required.")
        if default_root is None:
            default_root = next(iter(self.roots.values()))
        self.default_root = Path(default_root).expanduser().resolve(strict=False)

    def create_checkpoint(
        self,
        paths: Iterable[Path | str],
        *,
        label: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> FileCheckpointManifest:
        requested = list(paths)
        if not requested:
            raise FileCheckpointError("Cannot create a checkpoint without paths.")
        self._ensure_storage()
        checkpoint_id = _checkpoint_id()
        scopes: list[FileCheckpointScope] = []
        entries: list[FileCheckpointEntry] = []
        seen: set[str] = set()

        for raw_path in requested:
            path = self._resolve_input_path(raw_path)
            root_name, relative_path = self._root_for_path(path)
            self._reject_storage_path(path)
            kind = self._scope_kind(path)
            scopes.append(
                FileCheckpointScope(
                    path=str(path),
                    root_name=root_name,
                    relative_path=relative_path,
                    kind=kind,
                    existed=kind != "missing",
                )
            )
            if kind == "directory":
                for child in self._iter_scope_files(path):
                    key = str(child)
                    if key in seen:
                        continue
                    seen.add(key)
                    entries.append(self._entry_for_path(child))
            elif kind in {"file", "missing"}:
                key = str(path)
                if key not in seen:
                    seen.add(key)
                    entries.append(self._entry_for_path(path))

        manifest = FileCheckpointManifest(
            checkpoint_id=checkpoint_id,
            label=label,
            metadata=dict(metadata or {}),
            roots={name: str(path) for name, path in self.roots.items()},
            scopes=scopes,
            entries=sorted(entries, key=lambda row: row.path),
        )
        self._write_manifest(manifest)
        return manifest

    def list_checkpoints(self, *, limit: int | None = None) -> list[FileCheckpointManifest]:
        manifest_dir = self._manifest_dir()
        if not manifest_dir.exists():
            return []
        rows = [self._load_manifest_path(path) for path in sorted(manifest_dir.glob("*.json"))]
        rows.sort(key=lambda row: row.created_at, reverse=True)
        return rows[: max(0, int(limit))] if limit is not None else rows

    def get_checkpoint(self, checkpoint_id: str) -> FileCheckpointManifest:
        path = self._manifest_path(checkpoint_id)
        if not path.is_file():
            raise FileCheckpointError(f"Checkpoint not found: {checkpoint_id}")
        return self._load_manifest_path(path)

    def diff_against_checkpoint(self, checkpoint_id: str) -> FileCheckpointDiff:
        manifest = self.get_checkpoint(checkpoint_id)
        entries: list[FileCheckpointDiffEntry] = []
        seen = set()
        manifest_paths = {entry.path for entry in manifest.entries}

        for entry in manifest.entries:
            entries.append(self._diff_entry(entry))
            seen.add(entry.path)

        for scope in manifest.scopes:
            if scope.kind != "directory":
                continue
            scope_path = Path(scope.path)
            if not scope_path.exists():
                continue
            for child in self._iter_scope_files(scope_path):
                child_key = str(child)
                if child_key in manifest_paths or child_key in seen:
                    continue
                seen.add(child_key)
                entries.append(
                    FileCheckpointDiffEntry(
                        path=child_key,
                        status="added",
                        reason="new file under checkpointed directory",
                        after_sha256=_sha256_file(child) if child.is_file() else None,
                    )
                )

        entries.sort(key=lambda row: row.path)
        summary: dict[str, int] = {
            status: 0 for status in ("added", "modified", "deleted", "unchanged")
        }
        for entry in entries:
            summary[entry.status] += 1
        return FileCheckpointDiff(
            checkpoint_id=manifest.checkpoint_id,
            entries=entries,
            summary=summary,
        )

    def rewind(
        self, checkpoint_id: str, *, remove_extra: bool = True
    ) -> FileCheckpointRewindResult:
        manifest = self.get_checkpoint(checkpoint_id)
        result = FileCheckpointRewindResult(checkpoint_id=checkpoint_id)

        if remove_extra:
            for diff_entry in self.diff_against_checkpoint(checkpoint_id).entries:
                if diff_entry.status != "added":
                    continue
                path = Path(diff_entry.path)
                if not self._managed_by_manifest(manifest, path):
                    continue
                try:
                    if _path_exists(path):
                        _remove_path(path)
                        result.deleted.append(str(path))
                except Exception as exc:  # noqa: BLE001
                    result.errors.append(f"{path}: {exc}")

        for entry in manifest.entries:
            path = Path(entry.path)
            try:
                self._restore_entry(entry, path, result)
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"{path}: {exc}")

        for scope in manifest.scopes:
            if scope.kind == "missing":
                _prune_empty_dirs(Path(scope.path), stop_at=Path(scope.path).parent)
            elif scope.kind == "directory":
                _prune_empty_dirs(Path(scope.path), stop_at=Path(scope.path))
        return result

    def _restore_entry(
        self,
        entry: FileCheckpointEntry,
        path: Path,
        result: FileCheckpointRewindResult,
    ) -> None:
        self._root_for_path(path)
        if not entry.existed or entry.kind == "missing":
            if _path_exists(path):
                _remove_path(path)
                result.deleted.append(str(path))
            return

        path.parent.mkdir(parents=True, exist_ok=True)
        if entry.kind == "file":
            if not entry.blob_path:
                raise FileCheckpointError("file entry has no blob path")
            blob_path = self.storage_root / entry.blob_path
            if not blob_path.is_file():
                raise FileCheckpointError(f"missing checkpoint blob: {entry.blob_path}")
            if _path_exists(path):
                _remove_path(path)
            shutil.copy2(blob_path, path)
            if entry.mode is not None:
                path.chmod(int(entry.mode))
            result.restored.append(str(path))
            return

        if entry.kind == "symlink":
            if entry.link_target is None:
                raise FileCheckpointError("symlink entry has no target")
            if _path_exists(path):
                _remove_path(path)
            path.symlink_to(entry.link_target)
            result.restored.append(str(path))

    def _entry_for_path(self, path: Path) -> FileCheckpointEntry:
        root_name, relative_path = self._root_for_path(path)
        if not _path_exists(path):
            return FileCheckpointEntry(
                path=str(path),
                root_name=root_name,
                relative_path=relative_path,
                kind="missing",
                existed=False,
            )
        if path.is_symlink():
            return FileCheckpointEntry(
                path=str(path),
                root_name=root_name,
                relative_path=relative_path,
                kind="symlink",
                link_target=os.readlink(path),
                mode=path.lstat().st_mode,
            )
        if not path.is_file():
            raise FileCheckpointError(f"Unsupported checkpoint path: {path}")
        digest = _sha256_file(path)
        blob_rel = Path("blobs") / digest[:2] / digest
        blob_abs = self.storage_root / blob_rel
        blob_abs.parent.mkdir(parents=True, exist_ok=True)
        if not blob_abs.exists():
            shutil.copy2(path, blob_abs)
        stat = path.stat()
        return FileCheckpointEntry(
            path=str(path),
            root_name=root_name,
            relative_path=relative_path,
            kind="file",
            sha256=digest,
            size=stat.st_size,
            mode=stat.st_mode,
            blob_path=blob_rel.as_posix(),
        )

    def _diff_entry(self, entry: FileCheckpointEntry) -> FileCheckpointDiffEntry:
        path = Path(entry.path)
        if not entry.existed or entry.kind == "missing":
            if _path_exists(path):
                return FileCheckpointDiffEntry(
                    path=str(path),
                    status="added",
                    reason="path did not exist at checkpoint",
                    after_sha256=_sha256_file(path) if path.is_file() else None,
                )
            return FileCheckpointDiffEntry(path=str(path), status="unchanged")

        if not _path_exists(path):
            return FileCheckpointDiffEntry(
                path=str(path),
                status="deleted",
                reason="path missing",
                before_sha256=entry.sha256,
            )

        if entry.kind == "symlink":
            if not path.is_symlink():
                return FileCheckpointDiffEntry(
                    path=str(path), status="modified", reason="kind changed"
                )
            target = os.readlink(path)
            if target != entry.link_target:
                return FileCheckpointDiffEntry(
                    path=str(path),
                    status="modified",
                    reason="symlink target changed",
                )
            return FileCheckpointDiffEntry(path=str(path), status="unchanged")

        if not path.is_file() or path.is_symlink():
            return FileCheckpointDiffEntry(path=str(path), status="modified", reason="kind changed")
        digest = _sha256_file(path)
        if digest != entry.sha256:
            return FileCheckpointDiffEntry(
                path=str(path),
                status="modified",
                reason="content changed",
                before_sha256=entry.sha256,
                after_sha256=digest,
            )
        mode = path.stat().st_mode
        if entry.mode is not None and mode != entry.mode:
            return FileCheckpointDiffEntry(path=str(path), status="modified", reason="mode changed")
        return FileCheckpointDiffEntry(
            path=str(path),
            status="unchanged",
            before_sha256=entry.sha256,
            after_sha256=digest,
        )

    def _iter_scope_files(self, root: Path) -> Iterable[Path]:
        for current_root, dirnames, filenames in os.walk(root, followlinks=False):
            current = Path(current_root)
            dirnames[:] = [
                dirname for dirname in dirnames if not self._excluded_path(current / dirname)
            ]
            for dirname in list(dirnames):
                path = current / dirname
                if path.is_symlink():
                    yield path
            for filename in filenames:
                path = current / filename
                if not self._excluded_path(path):
                    yield path

    def _excluded_path(self, path: Path) -> bool:
        if path.name in {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}:
            return True
        return _is_relative_to(path.resolve(strict=False), self.storage_root)

    def _scope_kind(self, path: Path) -> CheckpointScopeKind:
        if not _path_exists(path):
            return "missing"
        if path.is_dir() and not path.is_symlink():
            return "directory"
        return "file"

    def _resolve_input_path(self, raw_path: Path | str) -> Path:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = self.default_root / path
        return path.resolve(strict=False)

    def _root_for_path(self, path: Path) -> tuple[str, str]:
        resolved = path.resolve(strict=False)
        matches = [
            (name, root) for name, root in self.roots.items() if _is_relative_to(resolved, root)
        ]
        if not matches:
            raise FileCheckpointSafetyError(f"Path is outside checkpoint roots: {resolved}")
        name, root = max(matches, key=lambda item: len(str(item[1])))
        return name, resolved.relative_to(root).as_posix()

    def _reject_storage_path(self, path: Path) -> None:
        if _is_relative_to(path.resolve(strict=False), self.storage_root):
            raise FileCheckpointSafetyError("Cannot checkpoint the checkpoint storage directory.")

    def _managed_by_manifest(self, manifest: FileCheckpointManifest, path: Path) -> bool:
        try:
            self._root_for_path(path)
        except FileCheckpointSafetyError:
            return False
        if str(path) in {entry.path for entry in manifest.entries}:
            return True
        for scope in manifest.scopes:
            scope_path = Path(scope.path)
            if scope.kind == "directory" and _is_relative_to(
                path.resolve(strict=False), scope_path
            ):
                return True
            if scope.kind == "missing" and path.resolve(strict=False) == scope_path.resolve(
                strict=False
            ):
                return True
        return False

    def _ensure_storage(self) -> None:
        self._manifest_dir().mkdir(parents=True, exist_ok=True)
        (self.storage_root / "blobs").mkdir(parents=True, exist_ok=True)

    def _manifest_dir(self) -> Path:
        return self.storage_root / "manifests"

    def _manifest_path(self, checkpoint_id: str) -> Path:
        return self._manifest_dir() / f"{checkpoint_id}.json"

    def _write_manifest(self, manifest: FileCheckpointManifest) -> None:
        self._ensure_storage()
        path = self._manifest_path(manifest.checkpoint_id)
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp_path.replace(path)

    def _load_manifest_path(self, path: Path) -> FileCheckpointManifest:
        return FileCheckpointManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _path_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _prune_empty_dirs(path: Path, *, stop_at: Path) -> None:
    current = path
    stop = stop_at.resolve(strict=False)
    while current != stop and _is_relative_to(current.resolve(strict=False), stop):
        if not current.exists() or not current.is_dir():
            current = current.parent
            continue
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
