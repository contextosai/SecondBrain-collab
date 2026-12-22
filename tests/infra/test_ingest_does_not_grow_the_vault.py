"""Running ``sb ingest`` again must not write into a vault nobody has edited.

Ingest files a normalised copy of each note. The next run saw those copies as
new notes and filed copies of them, so three notes became six, nine, twelve...
"""

from __future__ import annotations

from pathlib import Path

NOTE = (
    "# Roadmap\n\n## Decision\n\nDECISION: ship the roadmap in June.\n\n- Ben owns the follow-up\n"
)


def _ingest(vault: Path):
    from brain.cli.ingest import _run_capture_ingest

    return _run_capture_ingest(
        vault, recursive=True, force=False, project=None, tags=[], meeting=False, defer=False
    )


def _notes(vault: Path) -> set[str]:
    return {path.relative_to(vault).as_posix() for path in vault.rglob("*.md")}


def test_a_second_run_finds_nothing_to_do(test_env):
    from brain.config import get_settings

    vault = Path(get_settings().paths.vault)
    (vault / "roadmap.md").write_text(NOTE, encoding="utf-8")

    first = _ingest(vault)
    after_first = _notes(vault)
    assert first.error_count == 0
    assert len(after_first) > 1, "this test needs ingest to file a copy"

    second = _ingest(vault)
    assert second.indexed_count == 0
    assert _notes(vault) == after_first


def test_an_edited_note_is_still_picked_up(test_env):
    from brain.config import get_settings

    vault = Path(get_settings().paths.vault)
    note = vault / "roadmap.md"
    note.write_text(NOTE, encoding="utf-8")
    _ingest(vault)
    note.write_text(NOTE + "- Dev owns the budget sheet\n", encoding="utf-8")

    assert _ingest(vault).indexed_count == 1
