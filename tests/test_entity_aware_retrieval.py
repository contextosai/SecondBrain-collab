"""Entity-aware retrieval tests.

Guards two retrieval-layer features layered on top of the existing hybrid
fusion: (1) score boost when a query entity matches a chunk's persisted
entities, and (2) graph expansion that surfaces chunks sharing 2+ entities
with the current top seeds. Both behaviours must be on by default and
disable-able via env vars.
"""

from __future__ import annotations

import json
import subprocess
from unittest.mock import MagicMock

import pytest

from brain.retrieve.hybrid import (
    HybridRetriever,
    SearchResult,
    _parse_entities_field,
)

pytestmark = [pytest.mark.integration]


def _no_keyword_results(monkeypatch) -> None:
    """Stub ripgrep + filesystem keyword search to return zero results.

    Lets each test isolate the vector path — keyword results go through
    a separate code path that does not interact with entity metadata.
    """

    def _run(cmd, **kwargs):
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _run)


def _vector_record(
    *,
    content: str,
    source_path: str,
    score: float,
    entities: list[str],
    chunk_hash: str | None = None,
) -> dict:
    """Build a vector-store record matching the persisted shape."""
    return {
        "id": f"{source_path}#{chunk_hash or 'h'}",
        "content": content,
        "metadata": {
            "source_path": source_path,
            "anchor": "## A",
            "heading": "A",
            "chunk_hash": chunk_hash or "deadbeef00000000",
            "entities_json": json.dumps(entities),
            "relations_json": "[]",
        },
        "distance": 1 - score,
        "score": score,
    }


def _build_retriever(
    vector_records: list[dict],
    *,
    monkeypatch,
    tmp_path,
    enable_reranker: bool = False,
) -> HybridRetriever:
    """Construct a HybridRetriever wired to a MagicMock vector_store."""
    monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
    _no_keyword_results(monkeypatch)
    vector_store = MagicMock()
    vector_store.search.return_value = vector_records
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    return HybridRetriever(
        vector_store=vector_store,
        vault_path=vault,
        enable_reranker_by_default=enable_reranker,
    )


# ---- _parse_entities_field ----


class TestParseEntitiesField:
    def test_parses_json_string(self):
        assert _parse_entities_field(json.dumps(["Foo", "BAR"])) == ["foo", "bar"]

    def test_passes_through_list(self):
        assert _parse_entities_field(["Foo", "BAR"]) == ["foo", "bar"]

    def test_handles_none(self):
        assert _parse_entities_field(None) == []

    def test_handles_malformed_json(self):
        assert _parse_entities_field("{not valid json") == []

    def test_handles_non_list_json(self):
        assert _parse_entities_field('"a string"') == []


# ---- Entity boost: query entity in chunk metadata multiplies score ----


class TestEntityBoost:
    def test_query_entity_match_boosts_chunk_score(self, monkeypatch, tmp_path):
        records = [
            _vector_record(
                content="Acme launched Memory API.",
                source_path="/v/a.md",
                score=0.5,
                entities=["Acme", "Memory API"],
                chunk_hash="hashaaaaaaaaaaa1",
            ),
            _vector_record(
                content="Unrelated chunk about cats.",
                source_path="/v/b.md",
                score=0.5,
                entities=["Cat"],
                chunk_hash="hashbbbbbbbbbbb2",
            ),
        ]
        retriever = _build_retriever(records, monkeypatch=monkeypatch, tmp_path=tmp_path)
        # Boost should be on by default
        assert retriever.entity_boost_enabled is True

        results = retriever.search("Tell me about Acme", top_k=2)
        assert len(results) == 2
        # The chunk that mentions Acme should rank first.
        assert results[0].source_path == "/v/a.md"
        assert results[1].source_path == "/v/b.md"
        # Score on /v/a.md should reflect the 1.3x boost over the
        # vector-weighted base (0.5 * 0.7 = 0.35 → boosted 0.455);
        # /v/b.md keeps 0.35.
        assert results[0].score == pytest.approx(0.5 * 0.7 * 1.3)
        assert results[1].score == pytest.approx(0.5 * 0.7)

    def test_boost_disabled_via_env_var(self, monkeypatch, tmp_path):
        monkeypatch.setenv("SB_ENTITY_BOOST", "0")
        records = [
            _vector_record(
                content="Acme launched Memory API.",
                source_path="/v/a.md",
                score=0.5,
                entities=["Acme"],
                chunk_hash="hashaaaaaaaaaaa1",
            ),
        ]
        retriever = _build_retriever(records, monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert retriever.entity_boost_enabled is False
        results = retriever.search("Tell me about Acme", top_k=1)
        assert len(results) == 1
        # No boost — score stays at the fusion-weighted baseline.
        assert results[0].score == pytest.approx(0.5 * 0.7)

    def test_boost_disabled_via_constructor_overrides_env(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SB_ENTITY_BOOST", raising=False)
        monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
        _no_keyword_results(monkeypatch)
        vector_store = MagicMock()
        vector_store.search.return_value = []
        retriever = HybridRetriever(
            vector_store=vector_store,
            vault_path=tmp_path,
            enable_reranker_by_default=False,
            entity_boost_enabled=False,
        )
        assert retriever.entity_boost_enabled is False

    def test_boost_factor_is_tunable(self, monkeypatch, tmp_path):
        records = [
            _vector_record(
                content="Acme launched Memory API.",
                source_path="/v/a.md",
                score=0.5,
                entities=["Acme"],
                chunk_hash="hashaaaaaaaaaaa1",
            ),
        ]
        monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
        _no_keyword_results(monkeypatch)
        vector_store = MagicMock()
        vector_store.search.return_value = records
        retriever = HybridRetriever(
            vector_store=vector_store,
            vault_path=tmp_path,
            enable_reranker_by_default=False,
            entity_boost_factor=2.0,
            entity_expansion_enabled=False,
        )
        results = retriever.search("Tell me about Acme", top_k=1)
        assert results[0].score == pytest.approx(0.5 * 0.7 * 2.0)

    def test_boost_no_op_when_query_has_no_entities(self, monkeypatch, tmp_path):
        records = [
            _vector_record(
                content="Acme launched Memory API.",
                source_path="/v/a.md",
                score=0.5,
                entities=["Acme"],
                chunk_hash="hashaaaaaaaaaaa1",
            ),
        ]
        retriever = _build_retriever(records, monkeypatch=monkeypatch, tmp_path=tmp_path)
        # Lowercase question with no proper-noun entities → no boost.
        results = retriever.search("how does it work", top_k=1)
        assert len(results) == 1
        assert results[0].score == pytest.approx(0.5 * 0.7)


# ---- Graph expansion: chunks sharing 2+ entities with seeds ----


class TestEntityExpansion:
    def test_expansion_adds_chunks_sharing_two_entities(self, monkeypatch, tmp_path):
        # Seed chunk: surfaced via the original query, has two entities.
        # Expansion candidate: shares both entities — must be added.
        # Negative candidate: shares only one entity — must be excluded.
        seed = _vector_record(
            content="Antahkarana powers Acme personalisation.",
            source_path="/v/seed.md",
            score=0.6,
            entities=["Antahkarana", "Acme"],
            chunk_hash="hashseed00000001",
        )
        good = _vector_record(
            content="Acme uses Antahkarana for ranking.",
            source_path="/v/good.md",
            score=0.4,
            entities=["Antahkarana", "Acme", "Search"],
            chunk_hash="hashgood00000001",
        )
        weak = _vector_record(
            content="Acme flights overview.",
            source_path="/v/weak.md",
            score=0.4,
            entities=["Acme"],
            chunk_hash="hashweak00000001",
        )
        # First call to vector_store.search returns the seed only;
        # second call (made by expansion) returns all three so the
        # filter has something to choose from.
        monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
        _no_keyword_results(monkeypatch)
        vector_store = MagicMock()
        vector_store.search.side_effect = [
            [seed],  # original query
            [seed, good, weak],  # expansion query
        ]
        retriever = HybridRetriever(
            vector_store=vector_store,
            vault_path=tmp_path,
            enable_reranker_by_default=False,
        )
        assert retriever.entity_expansion_enabled is True
        results = retriever.search("tell me about Acme and Antahkarana", top_k=5)
        paths = [r.source_path for r in results]
        assert "/v/seed.md" in paths
        assert "/v/good.md" in paths, "expansion should have surfaced /v/good.md"
        assert "/v/weak.md" not in paths, "single-entity overlap must not expand"
        # Expanded result is tagged and discounted from the seed's score.
        good_result = next(r for r in results if r.source_path == "/v/good.md")
        assert good_result.source_type == "entity_expansion"
        seed_result = next(r for r in results if r.source_path == "/v/seed.md")
        # Discount applied to the seed's *fused* score (post-boost), so
        # the comparison is "expanded < seed" rather than equality.
        assert good_result.score == pytest.approx(seed_result.score * 0.7)

    def test_expansion_disabled_via_env_var(self, monkeypatch, tmp_path):
        monkeypatch.setenv("SB_ENTITY_EXPANSION", "0")
        seed = _vector_record(
            content="Antahkarana powers Acme personalisation.",
            source_path="/v/seed.md",
            score=0.6,
            entities=["Antahkarana", "Acme"],
            chunk_hash="hashseed00000001",
        )
        good = _vector_record(
            content="Acme uses Antahkarana for ranking.",
            source_path="/v/good.md",
            score=0.4,
            entities=["Antahkarana", "Acme"],
            chunk_hash="hashgood00000001",
        )
        monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
        _no_keyword_results(monkeypatch)
        vector_store = MagicMock()
        # If expansion runs, it would issue a 2nd call. Guard against that
        # by only providing one return value: side_effect would raise on
        # subsequent calls.
        vector_store.search.side_effect = [[seed]]
        retriever = HybridRetriever(
            vector_store=vector_store,
            vault_path=tmp_path,
            enable_reranker_by_default=False,
        )
        assert retriever.entity_expansion_enabled is False
        results = retriever.search("tell me about Acme and Antahkarana", top_k=5)
        # Only the seed survives — expansion never ran.
        assert [r.source_path for r in results] == ["/v/seed.md"]
        assert vector_store.search.call_count == 1
        _ = good  # silence unused-import-style lint

    def test_expansion_min_shared_threshold_is_two_by_default(self, monkeypatch, tmp_path):
        seed = _vector_record(
            content="Anchor for the seed.",
            source_path="/v/seed.md",
            score=0.6,
            entities=["Alpha", "Beta", "Gamma"],
            chunk_hash="hashseed00000001",
        )
        # Shares only Beta with seed → must NOT be expanded.
        single_overlap = _vector_record(
            content="Single overlap with seed.",
            source_path="/v/single.md",
            score=0.4,
            entities=["Beta", "Other"],
            chunk_hash="hashsingle000001",
        )
        # Shares Alpha + Beta with seed → must be expanded.
        double_overlap = _vector_record(
            content="Double overlap with seed.",
            source_path="/v/double.md",
            score=0.4,
            entities=["Alpha", "Beta"],
            chunk_hash="hashdouble000001",
        )
        monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
        _no_keyword_results(monkeypatch)
        vector_store = MagicMock()
        vector_store.search.side_effect = [
            [seed],
            [seed, single_overlap, double_overlap],
        ]
        retriever = HybridRetriever(
            vector_store=vector_store,
            vault_path=tmp_path,
            enable_reranker_by_default=False,
        )
        results = retriever.search("Alpha Beta Gamma", top_k=5)
        paths = [r.source_path for r in results]
        assert "/v/double.md" in paths
        assert "/v/single.md" not in paths


# ---- Both off: regression guard against today's behavior ----


class TestBothDisabledMatchesBaseline:
    def test_boost_and_expansion_off_preserves_fusion_only_ranking(self, monkeypatch, tmp_path):
        monkeypatch.setenv("SB_ENTITY_BOOST", "0")
        monkeypatch.setenv("SB_ENTITY_EXPANSION", "0")
        records = [
            _vector_record(
                content="Acme launched Memory API.",
                source_path="/v/a.md",
                score=0.5,
                entities=["Acme", "Memory API"],
                chunk_hash="hashaaaaaaaaaaa1",
            ),
            _vector_record(
                content="Unrelated chunk about cats.",
                source_path="/v/b.md",
                score=0.4,
                entities=["Cat"],
                chunk_hash="hashbbbbbbbbbbb2",
            ),
        ]
        retriever = _build_retriever(records, monkeypatch=monkeypatch, tmp_path=tmp_path)
        assert retriever.entity_boost_enabled is False
        assert retriever.entity_expansion_enabled is False
        results = retriever.search("Tell me about Acme", top_k=2)
        # Only fusion weighting (vector_weight=0.7) is applied.
        assert results[0].source_path == "/v/a.md"
        assert results[1].source_path == "/v/b.md"
        assert results[0].score == pytest.approx(0.5 * 0.7)
        assert results[1].score == pytest.approx(0.4 * 0.7)
        assert all(r.source_type == "vector" for r in results)


# ---- SearchResult plumbs entities from metadata ----


class TestSearchResultEntities:
    def test_vector_search_populates_entities_field(self, monkeypatch, tmp_path):
        records = [
            _vector_record(
                content="evidence",
                source_path="/v/x.md",
                score=0.9,
                entities=["Foo", "Bar"],
                chunk_hash="hashxxxxxxxxxxx1",
            )
        ]
        retriever = _build_retriever(records, monkeypatch=monkeypatch, tmp_path=tmp_path)
        out = retriever.vector_search("query", top_k=1)
        assert out[0].entities == ["foo", "bar"]

    def test_search_result_default_entities_is_none(self):
        r = SearchResult(
            content="x",
            source_path="/v/x.md",
            anchor="a",
            heading=None,
            score=0.9,
            source_type="vector",
        )
        assert r.entities is None
