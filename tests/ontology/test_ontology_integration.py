"""Integration tests: ontology wired into retriever, graph store, and context pack builder."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

from brain.ontology.service import OntologyService
from brain.graph.store import ContextGraphStore
from brain.graph.models import GraphNode
from brain.context_packs.builder import ContextPackBuilder


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_seeded_service(tmp_path) -> OntologyService:
    db = tmp_path / "test.db"
    from brain.state import run_migrations

    run_migrations(db)
    return OntologyService(db, auto_seed=True)


def _make_empty_service(tmp_path) -> OntologyService:
    db = tmp_path / "test.db"
    from brain.state import run_migrations

    run_migrations(db)
    return OntologyService(db, auto_seed=False)


def _make_mock_vector_store():
    vs = MagicMock()
    vs.search.return_value = []
    return vs


# ---------------------------------------------------------------------------
# HybridRetriever integration
# ---------------------------------------------------------------------------


def test_retriever_without_service_unchanged():
    """Without ontology_service, queries are passed through unchanged."""
    from brain.retrieve.hybrid import HybridRetriever

    vs = _make_mock_vector_store()
    retriever = HybridRetriever(vs, vault_path=None, enable_reranker_by_default=False)

    with (
        patch.object(retriever, "vector_search", return_value=[]) as mock_vs,
        patch.object(retriever, "keyword_search", return_value=[]),
    ):
        retriever.search("context pack")

    mock_vs.assert_called_once_with("context pack", top_k=10)


def test_retriever_with_service_expands_query(tmp_path):
    """With ontology_service seeded, matching aliases append to the query."""
    from brain.retrieve.hybrid import HybridRetriever

    svc = _make_seeded_service(tmp_path)
    vs = _make_mock_vector_store()
    retriever = HybridRetriever(
        vs, vault_path=None, ontology_service=svc, enable_reranker_by_default=False
    )

    # "DR" is a known alias for "Decision" in the glossary seeds
    captured = []

    def capture_kw(q, top_k):
        captured.append(q)
        return []

    with (
        patch.object(retriever, "vector_search", return_value=[]),
        patch.object(retriever, "keyword_search", side_effect=capture_kw),
    ):
        retriever.search("review the DR")

    assert captured, "keyword_search was never called"
    # The effective query should be longer than the original
    assert len(captured[0]) > len("review the DR")


def test_retriever_expansion_failure_silent(tmp_path):
    """Empty/unseeded DB → no expansion, search completes without raising."""
    from brain.retrieve.hybrid import HybridRetriever

    svc = _make_empty_service(tmp_path)
    vs = _make_mock_vector_store()
    retriever = HybridRetriever(
        vs, vault_path=None, ontology_service=svc, enable_reranker_by_default=False
    )

    with (
        patch.object(retriever, "vector_search", return_value=[]),
        patch.object(retriever, "keyword_search", return_value=[]),
    ):
        results = retriever.search("some query about DR and CP")

    assert isinstance(results, list)


# ---------------------------------------------------------------------------
# ContextGraphStore integration
# ---------------------------------------------------------------------------


def test_graph_store_warns_unknown_node_type(tmp_path, caplog):
    """Inserting a node with an unrecognized type emits a warning but still inserts."""
    db = tmp_path / "test.db"
    from brain.state import run_migrations

    run_migrations(db)
    svc = _make_seeded_service(tmp_path)

    store = ContextGraphStore(db, ontology_service=svc)
    node = GraphNode(node_id="n1", node_type="Doc", name="Test Doc")

    with caplog.at_level(logging.WARNING, logger="brain.graph.store"):
        store.upsert_node(node)

    # Warning must mention the bad type
    assert any("unrecognized node_type" in r.message for r in caplog.records)
    assert any("Doc" in r.message for r in caplog.records)

    # Node was still inserted
    results = store.query_nodes("Test Doc")
    assert len(results) == 1


def test_graph_store_no_warning_known_type(tmp_path, caplog):
    """A valid node type produces no warning."""
    db = tmp_path / "test.db"
    from brain.state import run_migrations

    run_migrations(db)
    svc = _make_seeded_service(tmp_path)

    store = ContextGraphStore(db, ontology_service=svc)
    node = GraphNode(node_id="n2", node_type="note", name="My Note")

    with caplog.at_level(logging.WARNING, logger="brain.graph.store"):
        store.upsert_node(node)

    warning_records = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warning_records) == 0


# ---------------------------------------------------------------------------
# ContextPackBuilder integration
# ---------------------------------------------------------------------------


def test_context_pack_builder_injects_ontology(tmp_path):
    """Builder with ontology_service sets pack.ontology_context to non-empty string."""
    svc = _make_seeded_service(tmp_path)
    vs = _make_mock_vector_store()

    from brain.retrieve.hybrid import HybridRetriever

    retriever = HybridRetriever(
        vs, vault_path=tmp_path, ontology_service=svc, enable_reranker_by_default=False
    )

    builder = ContextPackBuilder(retriever, vault_path=tmp_path, ontology_service=svc)
    pack = builder.build("test intent")

    assert isinstance(pack.ontology_context, str)
    assert len(pack.ontology_context) > 0
    assert "Entity" in pack.ontology_context or "note" in pack.ontology_context
