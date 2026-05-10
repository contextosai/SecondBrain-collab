"""Composable layered config loaders for committed + local + DB-backed registries."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import yaml


def load_yaml_file(path: Path | None) -> dict[str, Any]:
    """Load a YAML mapping from disk (missing/invalid files return empty mapping)."""
    if path is None or not Path(path).exists():
        return {}
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def load_json_file(path: Path | None) -> dict[str, Any]:
    """Load a JSON mapping from disk (missing/invalid files return empty mapping)."""
    if path is None or not Path(path).exists():
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def deep_merge_dict(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge nested mappings; lists/scalars are replaced by overlay values."""
    merged: dict[str, Any] = dict(base)
    for key, value in overlay.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = deep_merge_dict(current, value)
            continue
        merged[key] = value
    return merged


def read_registry_snapshot_payload(
    db_path: Path | None,
    *,
    scope: str,
    snapshot_name: str = "active",
) -> dict[str, Any]:
    """Load an optional snapshot payload from SQLite registry_snapshots table."""
    if db_path is None:
        return {}
    from brain.db.topology import StateDatabase, resolve_db_path

    path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)
    if not path.exists():
        return {}
    try:
        with sqlite3.connect(path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT payload_json
                FROM registry_snapshots
                WHERE scope = ? AND snapshot_name = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT 1
                """,
                (scope, snapshot_name),
            ).fetchone()
    except sqlite3.Error:
        return {}
    if row is None:
        return {}
    raw = row["payload_json"]
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def load_layered_payload(
    *,
    base_payload: dict[str, Any],
    repo_payload: dict[str, Any] | None = None,
    vault_payload: dict[str, Any] | None = None,
    snapshot_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply overlays in order: repo -> vault -> snapshot."""
    merged = dict(base_payload)
    for layer in (repo_payload or {}, vault_payload or {}, snapshot_payload or {}):
        if not isinstance(layer, dict) or not layer:
            continue
        merged = deep_merge_dict(merged, layer)
    return merged
