"""Reciprocal Rank Fusion fusion helper."""

from __future__ import annotations

import pytest

from brain.memory.scoring import rrf_fuse


def test_rrf_fuse_empty_returns_empty():
    assert rrf_fuse([]) == []


def test_rrf_fuse_single_list_preserves_order():
    fused = rrf_fuse([["a", "b", "c"]])
    assert [item_id for item_id, _ in fused] == ["a", "b", "c"]
    # Scores strictly decreasing (1/(60+1) > 1/(60+2) > 1/(60+3))
    scores = [score for _, score in fused]
    assert scores[0] > scores[1] > scores[2]


def test_rrf_fuse_overlap_boosts_consensus_items():
    # "x" appears at rank 1 in both lists; "a" appears only in list 1
    # at rank 1; "b" appears only in list 2 at rank 1. With uniform
    # weights, x should beat both of them.
    fused = rrf_fuse([["x", "a"], ["x", "b"]])
    ids = [item_id for item_id, _ in fused]
    assert ids[0] == "x"
    # a and b both rank 2 in their lone list — same score
    score_a = dict(fused)["a"]
    score_b = dict(fused)["b"]
    assert score_a == score_b


def test_rrf_fuse_ignores_duplicate_ids_within_one_rank_list():
    duplicated = rrf_fuse([["a", "a", "b"]])
    deduped = rrf_fuse([["a", "b"]])

    assert duplicated == deduped


def test_rrf_fuse_weights_skew_results():
    # Same overlap as above, but trust list 1 twice as much. "a" should
    # then beat "b" since list 1's contribution dominates.
    fused = rrf_fuse([["a"], ["b"]], weights=[2.0, 1.0])
    ids = [item_id for item_id, _ in fused]
    assert ids == ["a", "b"]


def test_rrf_fuse_zero_weight_skips_list():
    fused = rrf_fuse([["a", "b"], ["c", "d"]], weights=[1.0, 0.0])
    ids = [item_id for item_id, _ in fused]
    assert ids == ["a", "b"]


def test_rrf_fuse_rejects_mismatched_weights():
    with pytest.raises(ValueError):
        rrf_fuse([["a"], ["b"]], weights=[1.0])


def test_rrf_fuse_k_dampens_top_rank_advantage():
    # Larger k = top ranks contribute relatively less. The relative
    # advantage of rank 1 over rank 5 shrinks as k grows.
    small_k = dict(rrf_fuse([["a", "b", "c", "d", "e"]], k=5))
    large_k = dict(rrf_fuse([["a", "b", "c", "d", "e"]], k=500))
    ratio_small = small_k["a"] / small_k["e"]
    ratio_large = large_k["a"] / large_k["e"]
    assert ratio_small > ratio_large
