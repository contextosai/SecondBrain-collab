"""GFM / Obsidian checkbox tasks must surface in scan_open_loops."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.open_loops import resolve_open_loops, scan_open_loops


@pytest.fixture
def vault_with_mixed_markers(tmp_path: Path) -> Path:
    note = tmp_path / "mixed.md"
    note.write_text(
        "# Mixed open loops\n"
        "- [ ] obsidian unchecked task\n"
        "- [/] in progress task\n"
        "- [!] important task\n"
        "- [x] done already — skip me\n"
        "- [X] also done — skip me\n"
        "* [ ] alternative bullet\n"
        "TODO: legacy todo\n"
        "OPENLOOP: legacy openloop\n"
        "Plain prose, no marker.\n",
        encoding="utf-8",
    )
    return tmp_path


def test_gfm_unchecked_task_surfaces(vault_with_mixed_markers: Path):
    items = scan_open_loops(vault_with_mixed_markers)
    texts = [it["text"] for it in items]
    assert "obsidian unchecked task" in texts
    assert "alternative bullet" in texts


def test_checked_tasks_are_skipped(vault_with_mixed_markers: Path):
    items = scan_open_loops(vault_with_mixed_markers)
    texts = [it["text"] for it in items]
    assert not any("done already" in t for t in texts)
    assert not any("also done" in t for t in texts)


def test_in_progress_and_important_priorities(vault_with_mixed_markers: Path):
    items = scan_open_loops(vault_with_mixed_markers)
    by_text = {it["text"]: it for it in items}
    assert by_text["in progress task"]["kind"] == "TASK_DOING"
    assert by_text["important task"]["kind"] == "TASK_IMPORTANT"
    assert (
        by_text["important task"]["priority_score"]
        > by_text["obsidian unchecked task"]["priority_score"]
    )


def test_legacy_markers_still_recognised(vault_with_mixed_markers: Path):
    items = scan_open_loops(vault_with_mixed_markers)
    kinds = {it["kind"] for it in items}
    assert "TODO" in kinds
    assert "OPENLOOP" in kinds


def test_resolve_marks_gfm_box_as_done(tmp_path: Path):
    note = tmp_path / "n.md"
    note.write_text("- [ ] obsidian task to close\n", encoding="utf-8")
    resolved = resolve_open_loops(tmp_path)
    assert len(resolved) == 1
    body = note.read_text(encoding="utf-8")
    assert "- [x] obsidian task to close" in body
