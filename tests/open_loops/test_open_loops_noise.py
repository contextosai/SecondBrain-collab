"""scan_open_loops must reject prose-substring false-positives and dedup.

The pre-fix `(TODO|OPENLOOP):?\\s*(.+)` regex matched any line containing the
substring "todo" anywhere — so "leptodon" (aardvark species) and similar prose
words flooded the open-loops output. These tests pin the contract.
"""

from __future__ import annotations

from pathlib import Path

from brain.open_loops import scan_open_loops


def test_prose_substring_does_not_match_legacy_marker(tmp_path: Path):
    note = tmp_path / "biology.md"
    note.write_text(
        "The aardvark species O. a. leptodon Hirst, 1906 lives in Africa.\n"
        "Other names: kordofanicus, lademanni, matschiei.\n",
        encoding="utf-8",
    )
    items = scan_open_loops(tmp_path)
    assert items == [], f"prose words containing 'todo' should not surface, got {items}"


def test_legacy_marker_must_be_line_start_or_list_prefix(tmp_path: Path):
    note = tmp_path / "mixed.md"
    note.write_text(
        "TODO: real one\n"
        "- TODO: list-prefixed real one\n"
        "  TODO: indented real one\n"
        "Some prose with TODO embedded mid-sentence.\n"
        "An openloop nested inside todoland.\n",
        encoding="utf-8",
    )
    items = scan_open_loops(tmp_path)
    texts = sorted(it["text"] for it in items)
    assert texts == ["indented real one", "list-prefixed real one", "real one"]


def test_oversize_line_is_dropped_as_garbage(tmp_path: Path):
    note = tmp_path / "log.md"
    long_body = "x" * 400
    note.write_text(
        f"TODO: {long_body}\n"
        "TODO: short real one\n",
        encoding="utf-8",
    )
    items = scan_open_loops(tmp_path)
    texts = [it["text"] for it in items]
    assert texts == ["short real one"]


def test_bracketed_page_citation_dropped_from_gfm(tmp_path: Path):
    note = tmp_path / "pdf.md"
    note.write_text(
        "- [ ] [[Page 1]] extracted-citation garbage\n"
        "- [ ] real authored task\n",
        encoding="utf-8",
    )
    items = scan_open_loops(tmp_path)
    texts = [it["text"] for it in items]
    assert texts == ["real authored task"]


def test_dedup_collapses_repeats_in_same_file(tmp_path: Path):
    note = tmp_path / "repeats.md"
    note.write_text(
        "- [ ] Schedule three working sessions\n"
        "Some prose.\n"
        "- [ ] Schedule three working sessions\n"
        "- [ ]   schedule THREE working sessions  \n",
        encoding="utf-8",
    )
    items = scan_open_loops(tmp_path)
    assert len(items) == 1
    assert items[0]["text"] == "Schedule three working sessions"
