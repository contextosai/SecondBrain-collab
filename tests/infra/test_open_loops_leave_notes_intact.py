"""Marking an item done changes that item and nothing else in the note."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.open_loops import resolve_open_loops, scan_open_loops


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("- TODO: Order hardware", "- DONE: Order hardware"),
        ("* TODO Order hardware", "* DONE: Order hardware"),
        ("    - TODO: Nested item", "    - DONE: Nested item"),
        ("TODO: Plain item", "DONE: Plain item"),
        ("## OPENLOOP: A heading", "## OPENLOOP: A heading"),
        ("- [ ] A checkbox", "- [x] A checkbox"),
    ],
)
def test_the_line_keeps_its_shape(tmp_path, before, after):
    note = tmp_path / "note.md"
    note.write_text(f"# Note\n\n{before}\n", encoding="utf-8")

    resolve_open_loops(tmp_path)

    assert note.read_text(encoding="utf-8") == f"# Note\n\n{after}\n"


@pytest.mark.parametrize("end", ["\n", "\r\n"])
@pytest.mark.parametrize("last_line_ends", [True, False])
def test_the_rest_of_the_note_is_byte_for_byte_the_same(tmp_path, end, last_line_ends):
    lines = ["# Note", "", "- TODO: Call Sam", "A form feed\x0cin a line", "Last line"]
    text = end.join(lines) + (end if last_line_ends else "")
    note = tmp_path / "note.md"
    note.write_bytes(text.encode())

    resolve_open_loops(tmp_path)

    assert note.read_bytes().decode() == text.replace("TODO", "DONE")


def test_items_in_deleted_notes_are_not_open(test_env):
    vault = test_env["vault"]
    (vault / ".trash").mkdir()
    (vault / ".trash" / "gone.md").write_text("- TODO: from a deleted note\n", encoding="utf-8")
    (vault / "live.md").write_text("- TODO: from a live note\n", encoding="utf-8")

    texts = [item["text"] for item in scan_open_loops(vault)]
    assert "from a live note" in texts
    assert "from a deleted note" not in texts

    today = CliRunner().invoke(app, ["today", "--json"])
    assert today.exit_code == 0
    assert json.loads(today.output)
    assert "from a deleted note" not in today.output
