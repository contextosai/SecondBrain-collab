"""Tests for token-scored command routing."""

from __future__ import annotations

import json


from brain.routing.scorer import CommandEntry, CommandScorer, RouteResult
from brain.routing.dispatcher import dispatch_query, DISPATCH_THRESHOLD


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _default_entries() -> list[CommandEntry]:
    return [
        CommandEntry("sb ask", "ask a question query vault semantic search"),
        CommandEntry("sb boot run", "run bootstrap startup stages environment check"),
        CommandEntry("sb kernel info", "kernel information capabilities"),
        CommandEntry("sb meeting extract", "extract meeting notes actions owners"),
    ]


# ---------------------------------------------------------------------------
# CommandScorer
# ---------------------------------------------------------------------------


def test_scorer_returns_route_result():
    """CommandScorer.score() returns a RouteResult."""
    scorer = CommandScorer(_default_entries())
    result = scorer.score("ask")
    assert isinstance(result, RouteResult)


def test_scorer_ask_query_has_matches():
    """Scoring 'ask' finds at least one match."""
    scorer = CommandScorer(_default_entries())
    result = scorer.score("ask")
    assert len(result.matches) > 0


def test_scorer_name_match_scores_higher_than_desc_only():
    """Name token matches score higher than description-only matches."""
    entries = [
        CommandEntry("sb ask", "query something"),
        CommandEntry("sb other", "ask is mentioned in description only"),
    ]
    scorer = CommandScorer(entries)
    result = scorer.score("ask")
    # The entry whose name is "sb ask" should outscore the description-only match
    assert result.top is not None
    assert result.top.entry.name == "sb ask"


def test_route_result_top_returns_highest_scored():
    """RouteResult.top is the highest-scored match."""
    scorer = CommandScorer(_default_entries())
    result = scorer.score("ask")
    if result.matches:
        assert result.top == result.matches[0]
        assert all(result.top.score >= m.score for m in result.matches)


def test_scorer_unknown_query_returns_empty_matches():
    """Scoring a random unknown string returns an empty matches list."""
    scorer = CommandScorer(_default_entries())
    result = scorer.score("xyz123unknown")
    assert result.matches == []


def test_scorer_tokenizes_natural_language_punctuation():
    """Punctuation in natural-language queries should not hide token matches."""
    scorer = CommandScorer(_default_entries())
    result = scorer.score("semantic search?")

    assert result.top is not None
    assert result.top.entry.name == "sb ask"
    assert "search" in result.top.matched_tokens


# ---------------------------------------------------------------------------
# dispatch_query
# ---------------------------------------------------------------------------


def test_dispatch_ask_question_top_match():
    """dispatch_query('ask a question') has sb ask as top match."""
    result = dispatch_query("ask a question")
    assert result.top is not None
    assert "ask" in result.top.entry.name.lower()


def test_dispatch_bootstrap_startup():
    """dispatch_query('bootstrap startup') returns sb boot run as top match."""
    result = dispatch_query("bootstrap startup")
    assert result.top is not None
    assert "boot" in result.top.entry.name.lower()


def test_dispatch_today_operator_query():
    """dispatch_query on daily operator language returns sb today or sb home."""
    result = dispatch_query("what should I do next today")
    assert result.top is not None
    assert result.top.entry.name in {"sb today", "sb home"}


def test_dispatch_meeting_prep_query():
    """dispatch_query on meeting preparation language returns sb meeting prep."""
    result = dispatch_query("prepare me for my next meeting")
    assert result.top is not None
    assert result.top.entry.name == "sb meeting prep"


def test_dispatch_project_continuity_query():
    """dispatch_query on project continuity returns sb projects brief."""
    result = dispatch_query("show me commands for project continuity")
    assert result.top is not None
    assert result.top.entry.name == "sb projects brief"


def test_dispatch_proactivity_review_query():
    """dispatch_query on stale-loop language returns sb proactivity review."""
    result = dispatch_query("review stale commitments and dormant projects")
    assert result.top is not None
    assert result.top.entry.name == "sb proactivity review"


def test_dispatch_decision_retrospective_query():
    """dispatch_query on decision outcome language returns sb decisions retrospective."""
    result = dispatch_query("review whether a decision aged well")
    assert result.top is not None
    assert result.top.entry.name == "sb decisions retrospective"


def test_dispatch_garbage_query_low_or_empty():
    """dispatch_query with nonsense returns empty or low-score matches."""
    result = dispatch_query("totally random garbage xyzzy")
    if result.matches:
        assert result.top.score < DISPATCH_THRESHOLD
    else:
        assert result.matches == []


# ---------------------------------------------------------------------------
# RouteResult serialisation
# ---------------------------------------------------------------------------


def test_route_result_to_dict_serialisable():
    """RouteResult.to_dict() is JSON-serialisable."""
    result = dispatch_query("ask a question")
    d = result.to_dict()
    json.dumps(d)  # must not raise
    assert "query" in d
    assert "matches" in d


# ---------------------------------------------------------------------------
# ScoredMatch score range
# ---------------------------------------------------------------------------


def test_scored_match_score_between_0_and_1():
    """ScoredMatch.score is between 0.0 and 1.0."""
    scorer = CommandScorer(_default_entries())
    result = scorer.score("ask question")
    for match in result.matches:
        assert 0.0 <= match.score <= 1.0, f"score out of range: {match.score}"
