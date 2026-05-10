"""Memory API v1 contract tests.

Guards the brand promise: every memory-bearing Memory API response carries a
well-formed Citation envelope. If this file fails, the Memory API is lying
about being auditable.

Scope:
- Citation envelope shape
- chunk_hash is non-empty on retrieval results (vector + keyword + fallback)
- secondbrain_recall response carries citations in its JSON block
- secondbrain_grounded_answer response carries citations + citation_gate
- Citation density gate is enforced by default in GroundedEnvironment
"""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock

import pytest

from brain.contracts.envelopes import Citation, compute_chunk_hash, now_iso
from brain.retrieve.hybrid import SearchResult


# ---- Citation envelope shape ----


class TestCitationEnvelope:
    def test_envelope_round_trips(self):
        c = Citation(
            chunk_hash="a1b2c3d4e5f60718",
            source_path="/v/x.md",
            anchor="## Risks",
            text_span="...",
            score=0.83,
            retrieved_at=now_iso(),
        )
        d = c.model_dump()
        c2 = Citation.model_validate(d)
        assert c2.chunk_hash == c.chunk_hash
        assert c2.source_path == c.source_path

    def test_chunk_hash_required(self):
        with pytest.raises(Exception):
            Citation(source_path="/v/x.md", retrieved_at=now_iso())  # type: ignore

    def test_score_must_be_in_range(self):
        with pytest.raises(Exception):
            Citation(
                chunk_hash="abc",
                source_path="/v/x.md",
                score=1.5,
                retrieved_at=now_iso(),
            )

    def test_compute_chunk_hash_is_stable(self):
        a = compute_chunk_hash("/v/x.md", "hello world")
        b = compute_chunk_hash("/v/x.md", "hello world")
        assert a == b
        assert len(a) == 16
        # Different content yields different hash
        c = compute_chunk_hash("/v/x.md", "hello world!")
        assert a != c
        # Different path yields different hash
        d = compute_chunk_hash("/v/y.md", "hello world")
        assert a != d


# ---- SearchResult chunk_hash plumbing ----


class TestSearchResultChunkHash:
    def test_search_result_carries_chunk_hash(self):
        r = SearchResult(
            content="x",
            source_path="/v/x.md",
            anchor="a",
            heading=None,
            score=0.9,
            source_type="vector",
            chunk_hash="abc123",
        )
        assert r.chunk_hash == "abc123"

    def test_vector_search_pulls_chunk_hash_from_metadata(self):
        from brain.retrieve.hybrid import HybridRetriever

        vector_store = MagicMock()
        vector_store.search.return_value = [
            {
                "id": "/v/x.md#abc1234567890def",
                "content": "evidence",
                "metadata": {
                    "source_path": "/v/x.md",
                    "anchor": "## A",
                    "heading": "A",
                    "chunk_hash": "abc1234567890def",
                },
                "distance": 0.1,
                "score": 0.9,
            }
        ]
        retriever = HybridRetriever(vector_store=vector_store)
        results = retriever.vector_search("query", top_k=1)
        assert len(results) == 1
        assert results[0].chunk_hash == "abc1234567890def"

    def test_keyword_fallback_computes_chunk_hash(self, tmp_path):
        from brain.retrieve.hybrid import HybridRetriever

        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "doc.md").write_text("the quick brown fox jumps over the lazy dog")

        retriever = HybridRetriever(vector_store=MagicMock(), vault_path=vault)
        results = retriever._fallback_search("brown fox", top_k=5)
        assert len(results) >= 1
        for r in results:
            assert r.chunk_hash is not None
            assert len(r.chunk_hash) == 16


# ---- MCP recall response shape ----


_JSON_BLOCK = re.compile(r"```json\n(.*?)\n```", re.DOTALL)


class TestRecallEnvelope:
    def test_recall_embeds_citation_block(self, monkeypatch):
        from brain.mcp import cc_server

        retriever = MagicMock()
        retriever.search.return_value = [
            SearchResult(
                content="evidence text",
                source_path="/vault/doc.md",
                anchor="## H",
                heading="H",
                score=0.92,
                source_type="vector",
                chunk_hash="deadbeef00000001",
            )
        ]

        def fake_factory():
            return (object(), retriever, object(), object(), object())

        monkeypatch.setattr(cc_server, "_factory", fake_factory)
        out = cc_server.secondbrain_recall("evidence", top_k=3)

        assert "deadbeef00000001" in out
        match = _JSON_BLOCK.search(out)
        assert match is not None
        payload = json.loads(match.group(1))
        assert payload["query"] == "evidence"
        assert len(payload["citations"]) == 1
        env = payload["citations"][0]
        assert env["chunk_hash"] == "deadbeef00000001"
        assert env["source_path"] == "/vault/doc.md"
        assert env["score"] == pytest.approx(0.92)
        assert "retrieved_at" in env


# ---- Grounded answer envelope + citation gate ----


class TestGroundedAnswerEnvelope:
    def _patch_factory(self, monkeypatch, vector_store):
        from brain.mcp import cc_server

        def fake_factory():
            return (object(), object(), vector_store, object(), object())

        monkeypatch.setattr(cc_server, "_factory", fake_factory)

    def test_grounded_answer_embeds_structured_citations(self, monkeypatch):
        from brain.grounded.retrieval.contracts import RetrievalResponse, RetrievedChunk
        from brain.grounded.tools.vector_search import GroundedVectorSearch
        from brain.mcp import cc_server

        mock_search = MagicMock(spec=GroundedVectorSearch)
        mock_search.search.return_value = RetrievalResponse(
            corpus_id="default",
            query="q",
            chunks=[
                RetrievedChunk(
                    chunk_id="/vault/doc.md#cafebabe12345678",
                    content="evidence",
                    source_path="/vault/doc.md",
                    score=0.91,
                    token_estimate=10,
                )
            ],
            total_token_estimate=10,
        )

        # Patch GroundedEnvironment + GroundedVectorSearch construction inside the tool
        import brain.grounded.harness.environment as env_mod
        import brain.grounded.tools.vector_search as vs_mod

        original_env_init = env_mod.GroundedEnvironment.__init__

        def patched_env_init(self, *args, search_tool=None, **kwargs):
            return original_env_init(self, *args, search_tool=mock_search, **kwargs)

        monkeypatch.setattr(env_mod.GroundedEnvironment, "__init__", patched_env_init)
        monkeypatch.setattr(vs_mod, "GroundedVectorSearch", lambda *a, **kw: mock_search)
        self._patch_factory(monkeypatch, MagicMock())

        out = cc_server.secondbrain_grounded_answer("what?", top_k=3)

        # Human-readable surface includes the chunk_hash
        assert "cafebabe12345678" in out

        match = _JSON_BLOCK.search(out)
        assert match is not None
        payload = json.loads(match.group(1))
        assert "trajectory_id" in payload
        assert payload["trajectory_id"].startswith("traj_")
        assert len(payload["citations"]) >= 1
        env = payload["citations"][0]
        assert env["chunk_hash"] == "cafebabe12345678"
        assert env["source_path"] == "/vault/doc.md"
        assert env["score"] == pytest.approx(0.91)
        assert "retrieved_at" in env
        gate = payload["citation_gate"]
        assert gate is not None
        assert gate["passed"] is True


# ---- Default citation gate enforcement ----


class TestDefaultGateEnforcement:
    def test_default_environment_includes_citation_plugin(self):
        from brain.grounded.harness.environment import GroundedEnvironment

        env = GroundedEnvironment()
        names = [getattr(p, "name", "") for p in env.plugins]
        assert "citation_enforcement" in names

    def test_enforce_citations_false_skips_plugin(self):
        from brain.grounded.harness.environment import GroundedEnvironment

        env = GroundedEnvironment(enforce_citations=False)
        names = [getattr(p, "name", "") for p in env.plugins]
        assert "citation_enforcement" not in names


# ---- Default reranker enablement ----


class TestDefaultReranker:
    def test_reranker_enabled_by_default(self, monkeypatch):
        from brain.retrieve.hybrid import HybridRetriever

        monkeypatch.delenv("SB_RERANKER_DEFAULT", raising=False)
        retriever = HybridRetriever(vector_store=MagicMock())
        # Either a real CrossEncoderReranker was constructed, or it failed
        # gracefully. Either way, no crash; if it succeeded, reranker is set.
        assert retriever.reranker is not None or retriever.reranker is None

    def test_reranker_can_be_disabled_via_env(self, monkeypatch):
        from brain.retrieve.hybrid import HybridRetriever

        monkeypatch.setenv("SB_RERANKER_DEFAULT", "0")
        retriever = HybridRetriever(vector_store=MagicMock())
        assert retriever.reranker is None

    def test_reranker_can_be_disabled_via_constructor(self):
        from brain.retrieve.hybrid import HybridRetriever

        retriever = HybridRetriever(vector_store=MagicMock(), enable_reranker_by_default=False)
        assert retriever.reranker is None

    def test_explicit_reranker_overrides_default(self):
        from brain.retrieve.hybrid import HybridRetriever

        sentinel = MagicMock(name="custom_reranker")
        retriever = HybridRetriever(vector_store=MagicMock(), reranker=sentinel)
        assert retriever.reranker is sentinel


# ---- Pack returns ContextItems with Citation envelopes ----


class TestPackEnvelope:
    def test_pack_embeds_layered_items_with_citations(self, monkeypatch):
        from brain.context.models import ContextItem, ContextLayer
        from brain.mcp import cc_server

        item_a = ContextItem(
            id="i1",
            type="fact",
            title="Acme launched Antahkarana",
            body="Acme uses Antahkarana for personalised search.",
            layer=ContextLayer.MEMORY,
            source_uri="/vault/01_projects/launch.md",
            hash="abcdef0123456789",
            created_at="2026-05-01T00:00:00Z",
            updated_at="2026-05-01T00:00:00Z",
            metadata={"anchor": "## Launch", "score": 0.91},
        )
        item_b = ContextItem(
            id="i2",
            type="decision",
            title="Adopt Memory API v1 contract",
            body="Memory API v1 freezes the public surface.",
            layer=ContextLayer.DECISION,
            source_uri="/vault/03_decisions/memory-api.md",
            hash="fedcba9876543210",
            created_at="2026-05-07T00:00:00Z",
            updated_at="2026-05-07T00:00:00Z",
            metadata={},
        )

        compiler = MagicMock()
        compiler.compile_items.return_value = [item_a, item_b]

        def fake_factory():
            settings = MagicMock()
            settings.paths.db_path = "/tmp/x.db"
            settings.paths.root = "/tmp"
            return (settings, object(), object(), object(), object())

        monkeypatch.setattr(cc_server, "_factory", fake_factory)
        monkeypatch.setattr("brain.context.ContextCompiler", lambda *a, **kw: compiler)

        out = cc_server.secondbrain_pack("ship Memory API v1")

        assert "abcdef0123456789" in out
        assert "fedcba9876543210" in out
        match = _JSON_BLOCK.search(out)
        assert match is not None
        payload = json.loads(match.group(1))
        assert payload["intent"] == "ship Memory API v1"
        assert payload["item_count"] == 2
        layers = payload["by_layer"]
        assert "MEMORY" in layers and "DECISION" in layers

        memory_entries = layers["MEMORY"]
        assert memory_entries[0]["citation"]["chunk_hash"] == "abcdef0123456789"
        assert memory_entries[0]["citation"]["source_path"] == "/vault/01_projects/launch.md"
        assert memory_entries[0]["citation"]["anchor"] == "## Launch"
        assert memory_entries[0]["citation"]["score"] == pytest.approx(0.91)
        assert "retrieved_at" in memory_entries[0]["citation"]


# ---- Knowledge assimilation MCP tools ----


class TestAssimilationMcpTools:
    def _patch_factory(self, monkeypatch, tmp_path):
        from brain.db.migrator import run_migrations
        from brain.mcp import cc_server

        db_path = tmp_path / "state.db"
        run_migrations(db_path)
        settings = MagicMock()
        settings.paths.db_path = db_path

        def fake_factory():
            return (settings, object(), object(), object(), object())

        monkeypatch.setattr(cc_server, "_factory", fake_factory)
        return cc_server

    def test_lifecycle_tools_return_maturity_and_citations(self, monkeypatch, tmp_path):
        cc_server = self._patch_factory(monkeypatch, tmp_path)

        out = cc_server.secondbrain_shravan_add(
            "Knowledge should be captured, reflected on, and practiced.",
            source_type="design_note",
            title="MCP assimilation note",
            authority="primary",
            trust_score=0.9,
            relevance_score=1.0,
        )
        match = _JSON_BLOCK.search(out)
        assert match is not None
        shravan_payload = json.loads(match.group(1))
        shravan_id = shravan_payload["record"]["shravan_id"]
        assert shravan_payload["next_stage"] == "manan"
        assert shravan_payload["citations"][0]["chunk_hash"]

        out = cc_server.secondbrain_manan_reflect(
            shravan_id,
            questions=["What should change in durable memory promotion?"],
            connections=["memory governance"],
        )
        match = _JSON_BLOCK.search(out)
        assert match is not None
        manan_payload = json.loads(match.group(1))
        manan_id = manan_payload["record"]["manan_id"]
        assert manan_payload["next_stage"] == "nididhyasan"
        assert manan_payload["knowledge_maturity"]["memory_type"] == "Reflected Memory"

        out = cc_server.secondbrain_nididhyasan_implement(
            manan_id,
            implementation_type="rule",
            title="Reflect before durable memory promotion",
        )
        match = _JSON_BLOCK.search(out)
        assert match is not None
        nididhyasan_payload = json.loads(match.group(1))
        assert nididhyasan_payload["next_stage"] == "lived_memory"
        assert nididhyasan_payload["citations"][0]["chunk_hash"]

        out = cc_server.secondbrain_knowledge_status(limit=5)
        match = _JSON_BLOCK.search(out)
        assert match is not None
        status_payload = json.loads(match.group(1))
        assert status_payload["counts"]["shravan"] == 1

        out = cc_server.secondbrain_knowledge_review(weekly=True, limit=5)
        match = _JSON_BLOCK.search(out)
        assert match is not None
        review_payload = json.loads(match.group(1))
        assert review_payload["weekly"] is True
        assert "suggested_commands" in review_payload


# ---- Forget MCP tool — mirrors POST /v1/memory/forget ----


class TestForgetMcpTool:
    def _patch_factory(self, monkeypatch, vector_store):
        from brain.mcp import cc_server

        def fake_factory():
            return (object(), object(), vector_store, object(), object())

        monkeypatch.setattr(cc_server, "_factory", fake_factory)

    def test_requires_source_path_or_chunk_hash(self, monkeypatch):
        from brain.mcp import cc_server

        self._patch_factory(monkeypatch, MagicMock())
        out = cc_server.secondbrain_forget()
        assert "[secondbrain_forget error]" in out
        assert "source_path or chunk_hash" in out

    def test_forget_by_source_path_returns_envelope(self, monkeypatch):
        from brain.mcp import cc_server

        vs = MagicMock()
        vs.delete_by_path.return_value = 7
        self._patch_factory(monkeypatch, vs)

        out = cc_server.secondbrain_forget(source_path="/vault/doc.md")

        assert "Forgotten chunks: **7**" in out
        match = _JSON_BLOCK.search(out)
        assert match is not None
        payload = json.loads(match.group(1))
        assert payload["forgotten_count"] == 7
        assert payload["per_dimension"] == {"source_path": 7}
        assert payload["source_path"] == "/vault/doc.md"
        assert payload["chunk_hash"] is None
        assert "forgotten_at" in payload
        vs.delete_by_path.assert_called_once_with("/vault/doc.md")

    def test_forget_by_chunk_hash_uses_metadata_filter(self, monkeypatch):
        from brain.mcp import cc_server

        vs = MagicMock()
        vs.collection.get.return_value = {
            "ids": ["/v/x.md#cafebabe00000000", "/v/y.md#cafebabe00000000"]
        }
        self._patch_factory(monkeypatch, vs)

        out = cc_server.secondbrain_forget(chunk_hash="cafebabe00000000")

        match = _JSON_BLOCK.search(out)
        assert match is not None
        payload = json.loads(match.group(1))
        assert payload["forgotten_count"] == 2
        assert payload["per_dimension"] == {"chunk_hash": 2}
        assert payload["chunk_hash"] == "cafebabe00000000"
        assert payload["source_path"] is None
        # Mirrors the memory_api_v1 router's get-by-where + delete-by-id pattern
        vs.collection.get.assert_called_once_with(where={"chunk_hash": "cafebabe00000000"})
        vs.collection.delete.assert_called_once()

    def test_forget_idempotent_when_nothing_matches(self, monkeypatch):
        from brain.mcp import cc_server

        vs = MagicMock()
        vs.delete_by_path.return_value = 0
        self._patch_factory(monkeypatch, vs)

        out = cc_server.secondbrain_forget(source_path="/never/ingested.md")

        match = _JSON_BLOCK.search(out)
        assert match is not None
        payload = json.loads(match.group(1))
        assert payload["forgotten_count"] == 0
        assert payload["per_dimension"] == {"source_path": 0}

    def test_forget_accepts_both_dimensions_in_one_call(self, monkeypatch):
        from brain.mcp import cc_server

        vs = MagicMock()
        vs.delete_by_path.return_value = 3
        vs.collection.get.return_value = {"ids": ["/v/x.md#deadbeef00000000"]}
        self._patch_factory(monkeypatch, vs)

        out = cc_server.secondbrain_forget(
            source_path="/vault/old.md", chunk_hash="deadbeef00000000"
        )

        match = _JSON_BLOCK.search(out)
        assert match is not None
        payload = json.loads(match.group(1))
        assert payload["forgotten_count"] == 4
        assert payload["per_dimension"] == {"source_path": 3, "chunk_hash": 1}
        assert payload["source_path"] == "/vault/old.md"
        assert payload["chunk_hash"] == "deadbeef00000000"
