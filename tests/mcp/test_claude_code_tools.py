"""Claude Code's tools return results, not errors about our own classes."""

from __future__ import annotations

import pytest

from brain.mcp import cc_server

TRANSCRIPT = """\
Sam: Action: Sam to email the vendor by 2026-01-05.
Priya: I will book the venue by Friday.
Risk: the vendor may be late with the contract.
"""


@pytest.fixture
def note(test_env, monkeypatch):
    monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
    note = test_env["vault"] / "launch.md"
    note.write_text("# Launch plan\n\nWe decided to launch on 2 February.\n", encoding="utf-8")
    return note


def test_ingest_reports_what_it_did(note):
    first = cc_server.secondbrain_ingest(str(note))
    again = cc_server.secondbrain_ingest(str(note))

    assert "1 files processed" in first
    assert "0 files processed, 0 chunks added, 1 skipped" in again


def test_meeting_extract_lists_actions_with_owner_and_date(test_env):
    output = cc_server.secondbrain_meeting_extract(TRANSCRIPT, title="Sync")

    assert "### Action items (2)" in output
    assert "[Sam] (due: 2026-01-05)" in output
    assert "[Priya] (due: Friday)" in output


def test_grounded_answer_cites_the_note(note):
    cc_server.secondbrain_ingest(str(note))

    output = cc_server.secondbrain_grounded_answer("When do we launch?")

    assert "2 February" in output
    assert "launch.md" in output
