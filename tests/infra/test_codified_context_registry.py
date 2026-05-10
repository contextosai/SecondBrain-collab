"""Tests for codified-context registry loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.config import get_context_subsystem_registry_path
from brain.context import ContextRegistryError, load_subsystems


def test_load_subsystems_from_committed_registry() -> None:
    entries = load_subsystems(get_context_subsystem_registry_path())
    ids = {entry.id for entry in entries}
    assert "orchestrator" in ids
    assert "context_packs" in ids
    assert "retrieval" in ids


def test_committed_registry_spec_docs_exist() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    entries = load_subsystems(get_context_subsystem_registry_path())
    missing = [
        doc for entry in entries for doc in entry.spec_docs if not (repo_root / doc).is_file()
    ]
    assert missing == []


def test_registry_rejects_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "context_subsystems.yaml"
    path.write_text(
        "version: '1.0'\n"
        "subsystems:\n"
        "  - id: duplicate\n"
        "    description: a\n"
        "  - id: duplicate\n"
        "    description: b\n",
        encoding="utf-8",
    )

    with pytest.raises(ContextRegistryError):
        load_subsystems(path)
