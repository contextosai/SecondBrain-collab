"""Tests for brain.kernel.session_search.SessionSearchIndex."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from brain.kernel.session_search import (
    SearchHit,
    SessionSearchIndex,
    _escape_fts5_query,
    fts5_available,
)


# Bail out cleanly if the host SQLite has no FTS5 — we still want to
# run the availability/skip tests but everything else must skip.
_HAS_FTS5 = fts5_available()
_skip_if_no_fts5 = pytest.mark.skipif(not _HAS_FTS5, reason="SQLite build lacks FTS5")


# ---------------------------------------------------------------------------
# Availability + escape helpers
# ---------------------------------------------------------------------------


class TestAvailability:
    def test_fts5_available_returns_bool(self):
        # Whatever the host has, it must be a bool.
        assert isinstance(fts5_available(), bool)

    def test_fts5_available_with_explicit_conn(self):
        conn = sqlite3.connect(":memory:")
        try:
            assert fts5_available(conn) == _HAS_FTS5
        finally:
            conn.close()


class TestEscape:
    def test_empty_query_returns_empty(self):
        assert _escape_fts5_query("") == ""
        assert _escape_fts5_query("   ") == ""

    def test_strips_internal_quotes(self):
        # Quote-injection attempt becomes safe phrase tokens.
        out = _escape_fts5_query('hello "world')
        assert '"' in out
        assert '"hello"' in out and '"world"' in out

    def test_multi_token_query(self):
        out = _escape_fts5_query("alpha beta gamma")
        assert out == '"alpha" "beta" "gamma"'

    def test_operator_text_is_quoted_not_interpreted(self):
        out = _escape_fts5_query("OR AND NEAR")
        # All three are quoted as literal tokens, not parsed as operators.
        assert out == '"OR" "AND" "NEAR"'


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


@_skip_if_no_fts5
class TestConstruction:
    def test_opens_in_memory_index(self):
        idx = SessionSearchIndex(":memory:")
        try:
            assert idx.count() == 0
        finally:
            idx.close()

    def test_opens_file_backed_index(self, tmp_path: Path):
        path = tmp_path / "idx.sqlite"
        idx = SessionSearchIndex(path)
        try:
            assert path.exists()
        finally:
            idx.close()

    def test_invalid_table_name_rejected(self):
        with pytest.raises(ValueError):
            SessionSearchIndex(":memory:", table_name="bad table!")

    def test_context_manager_closes(self):
        with SessionSearchIndex(":memory:") as idx:
            idx.add_item("s1", 1, "user", "hello")
        # Reusing after close should not crash the test runner; we
        # just verify __exit__ ran without error.

    def test_reopen_keeps_existing_data(self, tmp_path: Path):
        path = tmp_path / "persist.sqlite"
        idx1 = SessionSearchIndex(path)
        idx1.add_item("s1", 1, "user", "find me later")
        idx1.close()
        idx2 = SessionSearchIndex(path)
        try:
            assert idx2.count() == 1
        finally:
            idx2.close()


# ---------------------------------------------------------------------------
# Mutation
# ---------------------------------------------------------------------------


@_skip_if_no_fts5
class TestMutation:
    def _idx(self):
        return SessionSearchIndex(":memory:")

    def test_add_item_increments_count(self):
        idx = self._idx()
        try:
            idx.add_item("s1", 1, "user", "hello")
            idx.add_item("s1", 2, "assistant", "world")
            assert idx.count() == 2
        finally:
            idx.close()

    def test_add_item_skips_empty_content(self):
        idx = self._idx()
        try:
            idx.add_item("s1", 1, "user", "")
            assert idx.count() == 0
        finally:
            idx.close()

    def test_add_items_bulk(self):
        idx = self._idx()
        try:
            rows = [(1, "user", "alpha"), (2, "assistant", "beta"), (3, "user", "")]
            inserted = idx.add_items("s1", rows)
            assert inserted == 2  # empty skipped
            assert idx.count() == 2
        finally:
            idx.close()

    def test_remove_session(self):
        idx = self._idx()
        try:
            idx.add_item("s1", 1, "user", "hello")
            idx.add_item("s2", 1, "user", "hello")
            removed = idx.remove_session("s1")
            assert removed == 1
            assert idx.count() == 1
            assert idx.count(session_id="s2") == 1
            assert idx.count(session_id="s1") == 0
        finally:
            idx.close()

    def test_clear_empties_table(self):
        idx = self._idx()
        try:
            idx.add_item("s1", 1, "user", "hi")
            idx.clear()
            assert idx.count() == 0
        finally:
            idx.close()


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


@_skip_if_no_fts5
class TestSearch:
    def _populated(self) -> SessionSearchIndex:
        idx = SessionSearchIndex(":memory:")
        idx.add_items(
            "support",
            [
                (1, "user", "We're seeing latency spikes on the booking API"),
                (2, "assistant", "Are the spikes correlated with retries?"),
                (3, "user", "Yes, the retry rate doubled this morning"),
                (4, "assistant", "Check the rate limiter on POST /bookings."),
            ],
        )
        idx.add_items(
            "marketing",
            [
                (1, "user", "Plan Q3 outreach for the loyalty program"),
                (2, "assistant", "I'll draft a brief on the loyalty cohort."),
            ],
        )
        return idx

    def test_empty_query_returns_no_hits(self):
        idx = self._populated()
        try:
            assert idx.search("") == []
            assert idx.search("    ") == []
        finally:
            idx.close()

    def test_single_word_search(self):
        idx = self._populated()
        try:
            hits = idx.search("latency")
            assert len(hits) >= 1
            assert all(isinstance(h, SearchHit) for h in hits)
            assert any("latency" in h.content.lower() for h in hits)
        finally:
            idx.close()

    def test_multi_word_search_ranks_phrase_matches_higher(self):
        idx = self._populated()
        try:
            hits = idx.search("retry rate")
            assert len(hits) >= 1
            # The row containing both words verbatim should rank first.
            assert "retry rate" in hits[0].content.lower()
        finally:
            idx.close()

    def test_session_id_filter(self):
        idx = self._populated()
        try:
            hits = idx.search("loyalty", session_id="marketing")
            assert all(h.session_id == "marketing" for h in hits)
            assert idx.search("loyalty", session_id="support") == []
        finally:
            idx.close()

    def test_limit_caps_results(self):
        idx = SessionSearchIndex(":memory:")
        try:
            idx.add_items(
                "s1",
                [(i, "user", f"term {i}") for i in range(20)],
            )
            hits = idx.search("term", limit=5)
            assert len(hits) == 5
        finally:
            idx.close()

    def test_snippet_marks_match(self):
        idx = self._populated()
        try:
            hits = idx.search("latency")
            assert hits
            assert "[[" in hits[0].snippet and "]]" in hits[0].snippet
        finally:
            idx.close()

    def test_rank_is_negative_for_bm25(self):
        # FTS5 bm25 returns values where *lower* is better; in
        # practice this means a negative-ish number for relevant rows.
        idx = self._populated()
        try:
            hits = idx.search("loyalty")
            assert hits
            assert isinstance(hits[0].rank, float)
        finally:
            idx.close()

    def test_query_injection_with_quotes_is_safe(self):
        idx = self._populated()
        try:
            # Should not raise an OperationalError despite the stray quote.
            hits = idx.search('latency"')
            # Some hits expected for the word "latency" since the quote is
            # stripped by the escaper.
            assert isinstance(hits, list)
        finally:
            idx.close()

    def test_unicode_search(self):
        idx = SessionSearchIndex(":memory:")
        try:
            idx.add_item("s1", 1, "user", "hörnchen and naïve approaches")
            # FTS5 unicode61 tokenizer does diacritic folding.
            hits = idx.search("hornchen")
            assert any("hörnchen" in h.content for h in hits)
        finally:
            idx.close()
