"""Watch-folder helpers for drop-folder ingestion."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

MANIFEST_SUFFIX = ".sb.json"


def collect_watch_files(
    path: Path,
    *,
    supported_extensions: tuple[str, ...],
    skip_hidden: bool = True,
) -> list[Path]:
    """Collect supported files from a watch folder."""
    root = Path(path).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Path not found: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Watch path is not a directory: {root}")

    allowed = {ext.lower() for ext in supported_extensions}
    files: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_file():
            continue
        if skip_hidden and child.name.startswith("."):
            continue
        if child.suffix.lower() not in allowed:
            continue
        files.append(child)
    return files


def move_watch_file(path: Path, target_dir: Path) -> Path:
    """Move a watched file into a target directory with collision-safe naming."""
    source = Path(path).resolve()
    resolved_target_dir = Path(target_dir).resolve()
    resolved_target_dir.mkdir(parents=True, exist_ok=True)

    target = resolved_target_dir / source.name
    if target.exists():
        stem = source.stem
        suffix = source.suffix
        index = 1
        while target.exists():
            target = resolved_target_dir / f"{stem}-{index}{suffix}"
            index += 1

    return source.rename(target)


def archive_processed_file(path: Path, archive_dir: Path) -> Path:
    """Move a processed file into the archive directory."""
    return move_watch_file(path, archive_dir)


def quarantine_failed_file(path: Path, quarantine_dir: Path) -> Path:
    """Move a failed watch import into the quarantine directory."""
    return move_watch_file(path, quarantine_dir)


def write_watch_manifest(
    file_path: Path,
    *,
    original_path: str,
    disposition: str,
    status: str,
    capture_id: str | None = None,
    vault_path: str | None = None,
    error: str | None = None,
    metadata: dict | None = None,
    previous: dict | None = None,
) -> Path:
    """Write a sidecar manifest for a watched file outcome."""
    resolved = Path(file_path).resolve()
    manifest_path = resolved.with_name(f"{resolved.name}{MANIFEST_SUFFIX}")
    now = datetime.now(timezone.utc).isoformat()
    previous = previous or {}
    previous_metadata = previous.get("metadata") or {}
    merged_metadata = dict(previous_metadata)
    if metadata:
        merged_metadata.update(metadata)

    retry_count = int(previous.get("retry_count") or 0)
    if previous:
        retry_count += 1

    payload = {
        "recorded_at": previous.get("recorded_at") or now,
        "first_recorded_at": previous.get("first_recorded_at")
        or previous.get("recorded_at")
        or now,
        "status_updated_at": now,
        "last_updated_at": now,
        "original_path": original_path,
        "final_path": str(resolved),
        "disposition": disposition,
        "status": status,
        "capture_id": capture_id,
        "vault_path": vault_path,
        "error": error,
        "retry_count": retry_count,
        "metadata": merged_metadata,
    }
    manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest_path


def collect_watch_manifests(path: Path, *, skip_hidden: bool = True) -> list[Path]:
    """Collect sidecar manifests from a watch archive/quarantine directory."""
    root = Path(path).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Path not found: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Manifest path is not a directory: {root}")
    manifests: list[Path] = []
    for child in sorted(root.iterdir()):
        if not child.is_file():
            continue
        if skip_hidden and child.name.startswith("."):
            continue
        if child.name.endswith(MANIFEST_SUFFIX):
            manifests.append(child)
    return manifests


def load_watch_manifest(path: Path) -> dict:
    """Load one watch manifest JSON file."""
    manifest_path = Path(path).resolve()
    with open(manifest_path, encoding="utf-8") as handle:
        return json.load(handle)


def save_watch_manifest(path: Path, payload: dict) -> Path:
    """Persist a full watch manifest payload to disk."""
    manifest_path = Path(path).resolve()
    manifest_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest_path


def update_watch_manifest(
    path: Path,
    *,
    acknowledged: bool | None = None,
    note: str | None = None,
    metadata_updates: dict | None = None,
) -> dict:
    """Update acknowledgement or metadata fields on an existing watch manifest."""
    payload = load_watch_manifest(path)
    metadata = dict(payload.get("metadata") or {})
    if metadata_updates:
        metadata.update(metadata_updates)
    payload["metadata"] = metadata

    now = datetime.now(timezone.utc).isoformat()
    payload["last_updated_at"] = now
    if acknowledged is True:
        payload["acknowledged_at"] = now
        if note is not None:
            payload["acknowledgment_note"] = note
    elif acknowledged is False:
        payload.pop("acknowledged_at", None)
        payload.pop("acknowledgment_note", None)
        if note is not None:
            payload["acknowledgment_note"] = note
    elif note is not None:
        payload["acknowledgment_note"] = note

    save_watch_manifest(path, payload)
    return payload


def infer_file_path_from_manifest(path: Path) -> Path:
    """Infer the watched file path from a sidecar manifest path."""
    manifest_path = Path(path).resolve()
    if manifest_path.name.endswith(MANIFEST_SUFFIX):
        return manifest_path.with_name(manifest_path.name[: -len(MANIFEST_SUFFIX)])
    raise ValueError(f"Not a watch manifest: {manifest_path}")
