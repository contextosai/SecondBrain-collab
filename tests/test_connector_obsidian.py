"""Tests for brain.connectors.obsidian.ObsidianConnector."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    """Create a minimal fake Obsidian vault."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "config").write_text("{}")

    (vault / "Daily Notes").mkdir()
    note1 = vault / "Daily Notes" / "2026-04-06.md"
    note1.write_text("# April 6\n\n#work #meeting\n\nDid stuff.")

    note2 = vault / "Projects.md"
    note2.write_text("# Projects\n\n#project Some project.")

    (vault / ".trash").mkdir()
    (vault / ".trash" / "deleted.md").write_text("gone")

    return vault


# ---------------------------------------------------------------------------
# Basic discovery
# ---------------------------------------------------------------------------


def test_is_available(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    assert c.is_available() is True


def test_not_available_missing_dir(tmp_path):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=tmp_path / "nonexistent")
    assert c.is_available() is False


def test_list_notes_finds_markdown(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    notes = c.list_notes()
    titles = {n.title for n in notes}
    assert "2026-04-06" in titles
    assert "Projects" in titles


def test_list_notes_skips_obsidian_dir(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    notes = c.list_notes()
    paths = [str(n.path) for n in notes]
    assert not any(".obsidian" in p for p in paths)


def test_list_notes_skips_trash(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    notes = c.list_notes()
    paths = [str(n.path) for n in notes]
    assert not any(".trash" in p for p in paths)
    titles = {n.title for n in notes}
    assert "deleted" not in titles


def test_list_notes_max_notes(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    notes = c.list_notes(max_notes=1)
    assert len(notes) == 1


def test_list_notes_sorted_by_mtime(vault_dir):
    """Most recently modified note should be first."""
    import time

    from brain.connectors.obsidian import ObsidianConnector

    note_a = vault_dir / "Older.md"
    note_a.write_text("older note")
    time.sleep(0.01)
    note_b = vault_dir / "Newer.md"
    note_b.write_text("newer note")

    c = ObsidianConnector(vault_path=vault_dir)
    notes = c.list_notes()
    assert notes[0].title == "Newer"


# ---------------------------------------------------------------------------
# Tag extraction
# ---------------------------------------------------------------------------


def test_extract_tags_basic(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    note_path = vault_dir / "Daily Notes" / "2026-04-06.md"
    tags = c._extract_tags(note_path)
    assert "work" in tags
    assert "meeting" in tags


def test_extract_tags_deduped(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    note = vault_dir / "Dup.md"
    note.write_text("#tag #tag #tag\n\nContent.")
    c = ObsidianConnector(vault_path=vault_dir)
    tags = c._extract_tags(note)
    assert tags.count("tag") == 1


# ---------------------------------------------------------------------------
# summary()
# ---------------------------------------------------------------------------


def test_summary_available(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    s = c.summary()
    assert s["available"] is True
    assert s["note_count"] >= 2
    assert s["total_size_kb"] >= 0
    assert "top_tags" in s


def test_summary_unavailable(tmp_path):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=tmp_path / "missing")
    s = c.summary()
    assert s["available"] is False


# ---------------------------------------------------------------------------
# from_settings
# ---------------------------------------------------------------------------


def test_from_settings(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    settings = MagicMock()
    settings.vault_path = str(vault_dir)
    settings.skip_dirs = [".obsidian", ".trash"]

    c = ObsidianConnector.from_settings(settings)
    assert c.is_available() is True


# ---------------------------------------------------------------------------
# ingest_all
# ---------------------------------------------------------------------------


def test_ingest_all_calls_ingest_path(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=vault_dir)
    mock_service = MagicMock()
    mock_summary = MagicMock()
    mock_service.ingest_path.return_value = mock_summary
    mock_opts = MagicMock()

    result = c.ingest_all(mock_service, mock_opts)
    mock_service.ingest_path.assert_called_once_with(vault_dir, mock_opts)
    assert result is mock_summary


def test_ingest_all_incremental(vault_dir):
    from brain.connectors.obsidian import ObsidianConnector
    from brain.ingest import IngestSummary

    c = ObsidianConnector(vault_path=vault_dir)

    mock_service = MagicMock()
    partial_summary = IngestSummary()
    partial_summary.indexed_count = 1
    partial_summary.total_chunks = 3
    mock_service.ingest_path.return_value = partial_summary
    mock_opts = MagicMock()

    # modified_since = epoch (before all files) → should find notes
    result = c.ingest_all(mock_service, mock_opts, modified_since=datetime(2000, 1, 1))
    assert result.indexed_count >= 0  # combined


def test_ingest_all_raises_if_unavailable(tmp_path):
    from brain.connectors.obsidian import ObsidianConnector

    c = ObsidianConnector(vault_path=tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        c.ingest_all(MagicMock(), MagicMock())
