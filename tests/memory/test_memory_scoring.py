"""Adaptive lexical scoring for hybrid retrieval."""

from __future__ import annotations

from brain.memory.scoring import (
    adaptive_lexical_score,
    combine_scores,
    count_query_terms,
)


def test_count_query_terms_ignores_short_tokens():
    assert count_query_terms("python testing harness") == 3
    assert count_query_terms("a b c") == 0  # all tokens shorter than 2 chars
    assert count_query_terms("") == 0


def test_adaptive_lexical_score_zero_for_nonpositive_input():
    assert adaptive_lexical_score(0.0, "any") == 0.0
    assert adaptive_lexical_score(-3.5, "any") == 0.0


def test_adaptive_lexical_score_short_query_saturates_earlier():
    # For a short keyword query, a moderate raw score should land high in [0,1].
    short_query = "pytest"
    long_query = "the entire detailed test harness configuration with parallel xdist"

    raw = 6.0
    short_score = adaptive_lexical_score(raw, short_query)
    long_score = adaptive_lexical_score(raw, long_query)

    # Short queries hit midpoint at 5.0; long queries midpoint shifts higher.
    assert short_score > long_score
    assert 0.0 < short_score <= 1.0
    assert 0.0 < long_score <= 1.0


def test_adaptive_lexical_score_long_query_curve():
    # Adding more terms shifts midpoint up — same raw score = lower normalized.
    five_terms = "python pytest test runner harness"
    twelve_terms = " ".join([f"term{i}" for i in range(1, 13)])

    score_five = adaptive_lexical_score(8.0, five_terms)
    score_twelve = adaptive_lexical_score(8.0, twelve_terms)
    assert score_five > score_twelve


def test_combine_scores_threshold_gates_semantic():
    # Below threshold, semantic contribution is dropped even if very high.
    blended = combine_scores(
        semantic=0.55,
        lexical=0.0,
        semantic_threshold=0.6,
    )
    assert blended == 0.0


def test_combine_scores_returns_zero_for_all_zero_inputs():
    assert combine_scores(semantic=0.0, lexical=0.0) == 0.0


def test_combine_scores_caps_at_one():
    blended = combine_scores(semantic=1.0, lexical=1.0, entity_boost=1.0)
    assert blended == 1.0


def test_combine_scores_blends_lexical_when_semantic_passes():
    only_sem = combine_scores(semantic=0.8, lexical=0.0)
    sem_plus_lex = combine_scores(semantic=0.8, lexical=0.5)
    assert sem_plus_lex > only_sem
