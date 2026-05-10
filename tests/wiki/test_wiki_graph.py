"""Tests for WikiGraph — knowledge graph analysis over wiki pages.

Coverage:
- Graph construction: wikilink edges, shared-tag edges, shared-source edges
- Community detection (Louvain)
- God nodes
- Surprising connections
- BFS neighborhood expansion
- Shortest path
- Shared neighbors
- Suggested questions
- Stats summary
- Integration with WikiQuerier (graph BFS expansion)
- New CLI commands: graph, compare, synthesize
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brain.wiki.graph import EDGE_TYPED_RELATION, WikiGraph, _extract_wikilinks
from brain.wiki.models import WikiRelationship
from brain.wiki.models import WikiPageType
from brain.wiki.service import WikiService

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def wiki_dir(tmp_path: Path) -> Path:
    return tmp_path / "wiki"


@pytest.fixture
def svc(wiki_dir: Path) -> WikiService:
    return WikiService(wiki_dir)


@pytest.fixture
def wg(svc: WikiService) -> WikiGraph:
    return WikiGraph(svc)


def _make_page(
    svc: WikiService,
    title: str,
    pt: WikiPageType,
    body: str = "",
    tags: list[str] | None = None,
    sources: list[str] | None = None,
    relationships: list[WikiRelationship] | None = None,
):
    body = body or f"# {title}\n\nContent."
    return svc.create(
        title,
        pt,
        body,
        tags=tags or [],
        sources=sources or [],
        relationships=relationships or [],
    )


# ---------------------------------------------------------------------------
# _extract_wikilinks
# ---------------------------------------------------------------------------


class TestExtractWikilinks:
    def test_basic(self):
        assert _extract_wikilinks("See [[BERT]] for details.") == ["BERT"]

    def test_multiple(self):
        links = _extract_wikilinks("[[Alpha]] and [[Beta]] connect to [[Gamma]].")
        assert links == ["Alpha", "Beta", "Gamma"]

    def test_no_links(self):
        assert _extract_wikilinks("No links here.") == []

    def test_empty(self):
        assert _extract_wikilinks("") == []

    def test_nested_brackets_ignored(self):
        # Non-wikilink bracket patterns should not match
        links = _extract_wikilinks("[not a wikilink](url)")
        assert links == []


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------


class TestBuildGraph:
    def test_nodes_present(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Alpha", WikiPageType.ENTITY)
        _make_page(svc, "Beta", WikiPageType.CONCEPT)
        G = wg.build()
        assert "alpha" in G.nodes
        assert "beta" in G.nodes

    def test_wikilink_edge(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Alpha", WikiPageType.ENTITY, "# Alpha\n\nSee [[Beta]].")
        _make_page(svc, "Beta", WikiPageType.CONCEPT, "# Beta\n\nContent.")
        G = wg.build()
        assert G.has_edge("alpha", "beta")
        assert G.edges["alpha", "beta"]["relation"] == "wiki_link"

    def test_no_self_links(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Alpha", WikiPageType.ENTITY, "# Alpha\n\nSee [[Alpha]].")
        G = wg.build()
        assert not G.has_edge("alpha", "alpha")

    def test_shared_tag_edge(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Alpha", WikiPageType.ENTITY, tags=["ml"])
        _make_page(svc, "Beta", WikiPageType.CONCEPT, tags=["ml"])
        G = wg.build()
        assert G.has_edge("alpha", "beta")
        assert G.edges["alpha", "beta"]["relation"] == "shared_tag"

    def test_shared_source_edge(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Alpha", WikiPageType.ENTITY, sources=["paper.pdf"])
        _make_page(svc, "Beta", WikiPageType.CONCEPT, sources=["paper.pdf"])
        G = wg.build()
        assert G.has_edge("alpha", "beta")
        assert G.edges["alpha", "beta"]["relation"] == "shared_source"

    def test_wikilink_boosts_weight(self, svc: WikiService, wg: WikiGraph):
        # Shared tag + wikilink → weight > shared_tag alone
        _make_page(svc, "Alpha", WikiPageType.ENTITY, "# Alpha\n\nSee [[Beta]].", tags=["ml"])
        _make_page(svc, "Beta", WikiPageType.CONCEPT, tags=["ml"])
        G = wg.build()
        assert G.has_edge("alpha", "beta")
        # wiki_link(1.0) + shared_tag boost(0.4) = 1.4
        assert G.edges["alpha", "beta"]["weight"] >= 1.0

    def test_empty_wiki(self, svc: WikiService, wg: WikiGraph):
        G = wg.build()
        assert G.number_of_nodes() == 0
        assert G.number_of_edges() == 0

    def test_node_attrs(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "BERT", WikiPageType.ENTITY, tags=["ml", "nlp"])
        G = wg.build()
        d = G.nodes["bert"]
        assert d["label"] == "BERT"
        assert d["page_type"] == "entity"
        assert "ml" in d["tags"]

    def test_multiple_wikilinks_increase_weight(self, svc: WikiService, wg: WikiGraph):
        # Two pages each linking to each other → weight > 1.0
        _make_page(svc, "Alpha", WikiPageType.ENTITY, "# Alpha\n\nSee [[Beta]].")
        _make_page(svc, "Beta", WikiPageType.CONCEPT, "# Beta\n\nSee [[Alpha]].")
        G = wg.build()
        assert G.edges["alpha", "beta"]["weight"] > 1.0

    def test_typed_relationship_edge(self, svc: WikiService, wg: WikiGraph):
        _make_page(
            svc,
            "Redis",
            WikiPageType.ENTITY,
            relationships=[
                WikiRelationship(
                    target_slug="cache",
                    target_title="Cache",
                    relation="uses",
                    confidence=0.9,
                )
            ],
        )
        _make_page(svc, "Cache", WikiPageType.CONCEPT)
        G = wg.build()
        assert G.has_edge("redis", "cache")
        assert EDGE_TYPED_RELATION in G.edges["redis", "cache"]["relation_types"]


# ---------------------------------------------------------------------------
# Community detection
# ---------------------------------------------------------------------------


class TestCommunities:
    def test_small_graph_single_community(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY)
        _make_page(svc, "B", WikiPageType.CONCEPT)
        G = wg.build()
        comms = wg.communities(G)
        assert isinstance(comms, dict)
        assert all(isinstance(slugs, list) for slugs in comms.values())

    def test_all_nodes_assigned(self, svc: WikiService, wg: WikiGraph):
        for i in range(5):
            _make_page(svc, f"Page {i}", WikiPageType.CONCEPT)
        G = wg.build()
        comms = wg.communities(G)
        all_slugs = {s for slugs in comms.values() for s in slugs}
        assert all_slugs == set(G.nodes())

    def test_assign_communities_sets_attr(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT)
        G = wg.build()
        comms = wg.communities(G)
        wg.assign_communities(G, comms)
        for slug in G.nodes():
            assert "community" in G.nodes[slug]


# ---------------------------------------------------------------------------
# God nodes
# ---------------------------------------------------------------------------


class TestGodNodes:
    def test_returns_list_of_dicts(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Hub", WikiPageType.ENTITY, "# Hub\n\nSee [[A]] and [[B]] and [[C]].")
        _make_page(svc, "A", WikiPageType.CONCEPT)
        _make_page(svc, "B", WikiPageType.CONCEPT)
        _make_page(svc, "C", WikiPageType.CONCEPT)
        G = wg.build()
        gns = wg.god_nodes(G, top_n=3)
        assert isinstance(gns, list)
        assert all("slug" in g and "connections" in g for g in gns)

    def test_hub_is_top_god_node(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Hub", WikiPageType.ENTITY, "# Hub\n\nSee [[A]] and [[B]] and [[C]].")
        _make_page(svc, "A", WikiPageType.CONCEPT)
        _make_page(svc, "B", WikiPageType.CONCEPT)
        _make_page(svc, "C", WikiPageType.CONCEPT)
        G = wg.build()
        gns = wg.god_nodes(G, top_n=1)
        assert gns[0]["slug"] == "hub"
        assert gns[0]["connections"] == 3

    def test_no_isolated_nodes_in_god_nodes(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT)
        _make_page(svc, "Isolated", WikiPageType.CONCEPT)  # no links
        G = wg.build()
        gns = wg.god_nodes(G, top_n=10)
        slugs = [g["slug"] for g in gns]
        assert "isolated" not in slugs

    def test_top_n_respected(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "Hub", WikiPageType.ENTITY, "# Hub\n\nSee [[A]] [[B]] [[C]] [[D]].")
        for name in ["A", "B", "C", "D"]:
            _make_page(svc, name, WikiPageType.CONCEPT)
        G = wg.build()
        gns = wg.god_nodes(G, top_n=2)
        assert len(gns) <= 2


# ---------------------------------------------------------------------------
# Surprising connections
# ---------------------------------------------------------------------------


class TestSurprisingConnections:
    def _build_two_cluster_wiki(self, svc: WikiService) -> WikiGraph:
        # Cluster A: entity ↔ concept via tag "ml"
        _make_page(
            svc, "BERT", WikiPageType.ENTITY, "# BERT\n\nSee [[Self-Attention]].", tags=["ml"]
        )
        _make_page(svc, "Self-Attention", WikiPageType.CONCEPT, tags=["ml"])
        # Cluster B: entity ↔ concept via tag "ops"
        _make_page(
            svc, "Kubernetes", WikiPageType.ENTITY, "# K8s\n\nSee [[Deployment]].", tags=["ops"]
        )
        _make_page(svc, "Deployment", WikiPageType.CONCEPT, tags=["ops"])
        # Bridge: explicit cross-cluster wikilink
        _make_page(
            svc,
            "MLOps",
            WikiPageType.SYNTHESIS,
            "# MLOps\n\nBridges [[BERT]] and [[Kubernetes]].",
            tags=["cross"],
        )
        return WikiGraph(svc)

    def test_returns_list(self, svc: WikiService):
        wg = self._build_two_cluster_wiki(svc)
        G = wg.build()
        comms = wg.communities(G)
        wg.assign_communities(G, comms)
        sc = wg.surprising_connections(G, comms, top_n=3)
        assert isinstance(sc, list)

    def test_cross_community_links_are_surprising(self, svc: WikiService):
        wg = self._build_two_cluster_wiki(svc)
        G = wg.build()
        comms = wg.communities(G)
        wg.assign_communities(G, comms)
        sc = wg.surprising_connections(G, comms, top_n=5)
        # All returned connections should have source/target titles
        for conn in sc:
            assert "source_title" in conn
            assert "target_title" in conn

    def test_empty_wiki_no_surprises(self, svc: WikiService, wg: WikiGraph):
        G = wg.build()
        comms = wg.communities(G)
        sc = wg.surprising_connections(G, comms)
        assert sc == []


# ---------------------------------------------------------------------------
# BFS neighborhood
# ---------------------------------------------------------------------------


class TestBFSNeighborhood:
    def test_seeds_first(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT, "# B\n\nSee [[C]].")
        _make_page(svc, "C", WikiPageType.CONCEPT)
        G = wg.build()
        result = wg.bfs_neighborhood(G, ["a"], depth=2)
        assert result[0] == "a"  # seed is first
        assert "b" in result
        assert "c" in result

    def test_depth_1_only_direct_neighbors(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT, "# B\n\nSee [[C]].")
        _make_page(svc, "C", WikiPageType.CONCEPT)
        G = wg.build()
        result = wg.bfs_neighborhood(G, ["a"], depth=1)
        assert "a" in result
        assert "b" in result
        assert "c" not in result

    def test_missing_seed_ignored(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY)
        G = wg.build()
        result = wg.bfs_neighborhood(G, ["a", "nonexistent"], depth=1)
        assert "a" in result
        assert "nonexistent" not in result

    def test_no_duplicates(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]] and [[C]].")
        _make_page(svc, "B", WikiPageType.CONCEPT, "# B\n\nSee [[C]].")
        _make_page(svc, "C", WikiPageType.CONCEPT)
        G = wg.build()
        result = wg.bfs_neighborhood(G, ["a"], depth=2)
        assert len(result) == len(set(result))

    def test_empty_seeds(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY)
        G = wg.build()
        result = wg.bfs_neighborhood(G, [], depth=2)
        assert result == []


# ---------------------------------------------------------------------------
# Shortest path / shared neighbors
# ---------------------------------------------------------------------------


class TestGraphPaths:
    def test_shortest_path_direct(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT)
        G = wg.build()
        assert wg.shortest_path_length(G, "a", "b") == 1

    def test_shortest_path_indirect(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT, "# B\n\nSee [[C]].")
        _make_page(svc, "C", WikiPageType.ENTITY)
        G = wg.build()
        assert wg.shortest_path_length(G, "a", "c") == 2

    def test_shortest_path_disconnected(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY)
        _make_page(svc, "B", WikiPageType.CONCEPT)
        G = wg.build()
        assert wg.shortest_path_length(G, "a", "b") is None

    def test_shared_neighbors(self, svc: WikiService, wg: WikiGraph):
        # A → C ← B; C is a shared neighbor
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[C]].")
        _make_page(svc, "B", WikiPageType.CONCEPT, "# B\n\nSee [[C]].")
        _make_page(svc, "C", WikiPageType.SYNTHESIS)
        G = wg.build()
        shared = wg.shared_neighbors(G, "a", "b")
        assert "c" in shared

    def test_no_shared_neighbors(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[X]].")
        _make_page(svc, "B", WikiPageType.CONCEPT, "# B\n\nSee [[Y]].")
        _make_page(svc, "X", WikiPageType.CONCEPT)
        _make_page(svc, "Y", WikiPageType.CONCEPT)
        G = wg.build()
        shared = wg.shared_neighbors(G, "a", "b")
        assert shared == []

    def test_missing_node_returns_none(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY)
        G = wg.build()
        assert wg.shortest_path_length(G, "a", "nonexistent") is None


# ---------------------------------------------------------------------------
# Suggested questions
# ---------------------------------------------------------------------------


class TestSuggestQuestions:
    def test_returns_list(self, svc: WikiService, wg: WikiGraph):
        for i in range(4):
            _make_page(svc, f"Page {i}", WikiPageType.CONCEPT)
        G = wg.build()
        comms = wg.communities(G)
        questions = wg.suggest_questions(G, comms, top_n=5)
        assert isinstance(questions, list)

    def test_question_schema(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT)
        _make_page(svc, "C", WikiPageType.CONCEPT)  # isolated
        G = wg.build()
        comms = wg.communities(G)
        questions = wg.suggest_questions(G, comms, top_n=10)
        for q in questions:
            assert "type" in q
            assert "question" in q
            assert "why" in q

    def test_top_n_respected(self, svc: WikiService, wg: WikiGraph):
        for i in range(6):
            _make_page(svc, f"P{i}", WikiPageType.CONCEPT)
        G = wg.build()
        comms = wg.communities(G)
        questions = wg.suggest_questions(G, comms, top_n=2)
        assert len(questions) <= 2


# ---------------------------------------------------------------------------
# Stats summary
# ---------------------------------------------------------------------------


class TestStats:
    def test_stats_keys(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY)
        G = wg.build()
        comms = wg.communities(G)
        s = wg.stats(G, comms)
        for key in (
            "total_pages",
            "total_edges",
            "num_communities",
            "god_nodes",
            "surprising_connections",
            "suggested_questions",
            "isolated_pages",
        ):
            assert key in s

    def test_stats_counts(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT)
        G = wg.build()
        comms = wg.communities(G)
        s = wg.stats(G, comms)
        assert s["total_pages"] == 2
        assert s["total_edges"] == 1
        assert "relation_counts" in s

    def test_isolated_in_stats(self, svc: WikiService, wg: WikiGraph):
        _make_page(svc, "A", WikiPageType.ENTITY, "# A\n\nSee [[B]].")
        _make_page(svc, "B", WikiPageType.CONCEPT)
        _make_page(svc, "C", WikiPageType.CONCEPT)  # isolated
        G = wg.build()
        comms = wg.communities(G)
        s = wg.stats(G, comms)
        assert "c" in s["isolated_pages"]


# ---------------------------------------------------------------------------
# Integration: WikiQuerier uses graph BFS expansion
# ---------------------------------------------------------------------------


class TestQuerierGraphExpansion:
    def test_query_uses_graph_context(self, svc: WikiService, wiki_dir: Path):
        """When wiki is large enough, graph BFS should surface connected pages."""
        from brain.wiki.index import WikiIndex
        from brain.wiki.query import WikiQuerier

        # Create a small connected wiki
        _make_page(
            svc,
            "BERT",
            WikiPageType.ENTITY,
            "# BERT\n\nBidirectional model. See [[Self-Attention]].",
            tags=["ml"],
        )
        _make_page(
            svc,
            "Self-Attention",
            WikiPageType.CONCEPT,
            "# Self-Attention\n\nAttention mechanism. See [[Transformer]].",
            tags=["ml"],
        )
        _make_page(
            svc,
            "Transformer",
            WikiPageType.ENTITY,
            "# Transformer\n\nAttention is all you need.",
            tags=["ml"],
        )
        _make_page(
            svc,
            "GPT",
            WikiPageType.ENTITY,
            "# GPT\n\nGenerative model. See [[Self-Attention]].",
            tags=["ml"],
        )
        _make_page(
            svc,
            "Neural Network",
            WikiPageType.CONCEPT,
            "# Neural Network\n\nFoundation.",
            tags=["ml"],
        )

        idx = WikiIndex(wiki_dir)
        idx.rebuild(list(svc.all_pages()))

        provider = MagicMock()
        resp = MagicMock()
        resp.text = "BERT is a bidirectional transformer model."
        provider.generate.return_value = resp

        result = WikiQuerier(svc, idx, provider).query("What is BERT?")
        assert "bert" in result.pages_consulted
        assert provider.generate.called


# ---------------------------------------------------------------------------
# CLI: new commands smoke tests
# ---------------------------------------------------------------------------


class TestWikiGraphCLI:
    def test_graph_help(self):
        from typer.testing import CliRunner
        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "graph", "--help"])
        assert result.exit_code == 0
        assert "god" in result.output.lower() or "graph" in result.output.lower()

    def test_compare_help(self):
        from typer.testing import CliRunner
        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "compare", "--help"])
        assert result.exit_code == 0

    def test_synthesize_help(self):
        from typer.testing import CliRunner
        from brain.cli import app

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "synthesize", "--help"])
        assert result.exit_code == 0

    def test_graph_json_empty(self, tmp_path: Path, monkeypatch):
        """Graph command returns valid JSON on an empty wiki."""
        from typer.testing import CliRunner
        from brain.cli import app
        from brain.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings.paths, "vault", tmp_path)

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "graph", "--json"])
        # Empty wiki exits with code 0 (early exit message)
        assert result.exit_code == 0

    def test_compare_missing_page_exits_nonzero(self, tmp_path: Path, monkeypatch):
        from typer.testing import CliRunner
        from brain.cli import app
        from brain.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings.paths, "vault", tmp_path)

        runner = CliRunner()
        result = runner.invoke(app, ["wiki", "compare", "no-such-page", "also-missing"])
        assert result.exit_code != 0
