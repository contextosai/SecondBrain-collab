"""Tests for brain.runtime.identity."""

from __future__ import annotations

import json
import os
from pathlib import Path

from brain.runtime.identity import (
    HostIdentity,
    ensure_identity,
    env_machine_id_override,
    identity_path,
    read_identity,
    rename_identity,
)


def test_ensure_creates_file(tmp_path: Path) -> None:
    identity = ensure_identity(tmp_path)
    p = identity_path(tmp_path)
    assert p.exists()
    data = json.loads(p.read_text())
    assert data["machine_id"] == identity.machine_id
    assert len(identity.machine_id) >= 16
    assert identity.hostname  # non-empty


def test_ensure_is_idempotent(tmp_path: Path) -> None:
    first = ensure_identity(tmp_path)
    second = ensure_identity(tmp_path)
    assert first.machine_id == second.machine_id
    assert first.created_at == second.created_at


def test_ensure_uses_label_override_only_on_creation(tmp_path: Path) -> None:
    first = ensure_identity(tmp_path, label_override="my-laptop")
    assert first.label == "my-laptop"
    # Override is ignored if file already exists — use rename_identity instead.
    second = ensure_identity(tmp_path, label_override="something-else")
    assert second.label == "my-laptop"


def test_read_returns_none_when_absent(tmp_path: Path) -> None:
    assert read_identity(tmp_path) is None


def test_read_returns_existing_record(tmp_path: Path) -> None:
    ensure_identity(tmp_path)
    fetched = read_identity(tmp_path)
    assert fetched is not None
    assert fetched.machine_id


def test_rename_preserves_machine_id(tmp_path: Path) -> None:
    original = ensure_identity(tmp_path)
    renamed = rename_identity(tmp_path, "new-label")
    assert renamed.machine_id == original.machine_id
    assert renamed.label == "new-label"
    reread = read_identity(tmp_path)
    assert reread is not None
    assert reread.label == "new-label"


def test_corrupted_file_triggers_recreate(tmp_path: Path) -> None:
    p = identity_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{ bad", encoding="utf-8")
    identity = ensure_identity(tmp_path)
    assert identity.machine_id
    assert json.loads(p.read_text())["machine_id"] == identity.machine_id


def test_env_override_helper(monkeypatch) -> None:
    monkeypatch.delenv("SB_MACHINE_ID", raising=False)
    assert env_machine_id_override() is None
    monkeypatch.setenv("SB_MACHINE_ID", "  abc123  ")
    assert env_machine_id_override() == "abc123"


def test_host_identity_from_dict_defaults() -> None:
    s = HostIdentity.from_dict({})
    assert s.machine_id
    assert s.hostname
    assert s.label
    assert s.schema_version >= 1


def test_identity_file_is_600_perms(tmp_path: Path) -> None:
    ensure_identity(tmp_path)
    mode = os.stat(identity_path(tmp_path)).st_mode & 0o777
    # atomic_write_json applies the requested mode atomically.
    assert mode == 0o600
