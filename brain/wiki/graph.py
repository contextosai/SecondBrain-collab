"""WikiGraph — NetworkX graph built from wiki page inter-links and metadata.

Graph representation of the wiki:
- Nodes  : wiki pages (slug as ID, title/type/tags as attrs)
- Edges  : [[wikilinks]] (relation=wiki_link), shared tags (shared_tag),
           shared sources (shared_source)
- Analysis: Louvain communities, hub nodes, surprising connections, BFS traversal
"""

from __future__ import annotations

import re
from typing import Final

import networkx as nx

from .service import WikiService

# Edge relation type constants — use these as values for the `relation` attribute.
EDGE_WIKI_LINK: Final = "wiki_link"  # Explicit [[page_title]] cross-reference
EDGE_SHARED_TAG: Final = "shared_tag"  # Pages that share one or more tags
EDGE_SHARED_SOURCE: Final = "shared_source"  # Pages citing the same source
EDGE_TYPED_RELATION: Final = "typed_relation"  # Structured relation extracted during ingest
EDGE_RELATION_TYPES: Final = frozenset(
    {EDGE_WIKI_LINK, EDGE_SHARED_TAG, EDGE_SHARED_SOURCE, EDGE_TYPED_RELATION}
)


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------


class WikiGraph:
    """Build and analyse a NetworkX graph from wiki page relationships."""

    def __init__(self, service: WikiService) -> None:
        self._svc = service

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------

    def build(self) -> nx.Graph:
        """Build graph from all wiki pages.

        Edge sources (in priority / weight order):
          1. [[wikilinks]]   — weight 1.0 (explicit cross-reference)
          2. shared_tag      — weight 0.4 per shared tag
          3. shared_source   — weight 0.3 per shared source
        """
        G: nx.Graph = nx.Graph()
        pages = list(self._svc.all_pages())

        # Nodes
        for page in pages:
            G.add_node(
                page.slug,
                label=page.title,
                page_type=page.page_type.value,
                tags=list(page.tags),
                sources=list(page.sources),
                confidence=page.confidence,
                effective_confidence=page.effective_confidence(),
                quality_score=page.quality_score,
                stale=page.is_stale(),
                tier=page.tier,
            )

        # Pre-populate the full slug set BEFORE computing any edges so that
        # forward references (a page linking to one that appears later in the
        # iteration) are never silently dropped.
        slug_set = {p.slug for p in pages}
        tag_index: dict[str, list[str]] = {}  # tag  → [slug, ...]
        src_index: dict[str, list[str]] = {}  # source → [slug, ...]

        for page in pages:
            # 1. Wikilink edges
            for link_text in _extract_wikilinks(page.body):
                target = self._svc.slugify(link_text)
                if target in slug_set and target != page.slug:
                    if G.has_edge(page.slug, target):
                        G.edges[page.slug, target]["weight"] += 0.5
                        _append_relation_type(G.edges[page.slug, target], EDGE_WIKI_LINK)
                    else:
                        G.add_edge(
                            page.slug,
                            target,
                            relation=EDGE_WIKI_LINK,
                            relation_types=[EDGE_WIKI_LINK],
                            weight=1.0,
                        )

            # 1b. Typed relationships extracted during ingest
            for rel in page.relationships:
                target = rel.target_slug or self._svc.slugify(rel.target_title)
                if target not in slug_set or target == page.slug:
                    continue
                edge_weight = _typed_relation_weight(rel.relation, rel.confidence)
                if G.has_edge(page.slug, target):
                    G.edges[page.slug, target]["weight"] += edge_weight
                    _append_relation_type(G.edges[page.slug, target], EDGE_TYPED_RELATION)
                    typed_relations = list(G.edges[page.slug, target].get("typed_relations") or [])
                    typed_relations.append(
                        {
                            "source_slug": page.slug,
                            "source_title": page.title,
                            "target_slug": target,
                            "target_title": rel.target_title,
                            "relation": rel.relation,
                            "confidence": rel.confidence,
                        }
                    )
                    G.edges[page.slug, target]["typed_relations"] = typed_relations
                else:
                    G.add_edge(
                        page.slug,
                        target,
                        relation=EDGE_TYPED_RELATION,
                        relation_types=[EDGE_TYPED_RELATION],
                        relation_type=rel.relation,
                        typed_relations=[
                            {
                                "source_slug": page.slug,
                                "source_title": page.title,
                                "target_slug": target,
                                "target_title": rel.target_title,
                                "relation": rel.relation,
                                "confidence": rel.confidence,
                            }
                        ],
                        weight=edge_weight,
                    )

            # Collect for co-occurrence edges
            for tag in page.tags:
                tag_index.setdefault(tag.lower(), []).append(page.slug)
            for src in page.sources:
                src_index.setdefault(src, []).append(page.slug)

        # 2. Shared-tag edges
        for tag, slugs in tag_index.items():
            for i, a in enumerate(slugs):
                for b in slugs[i + 1 :]:
                    if G.has_edge(a, b):
                        G.edges[a, b]["weight"] += 0.4
                        _append_relation_type(G.edges[a, b], EDGE_SHARED_TAG)
                    else:
                        G.add_edge(
                            a,
                            b,
                            relation=EDGE_SHARED_TAG,
                            relation_types=[EDGE_SHARED_TAG],
                            weight=0.4,
                            shared_tag=tag,
                        )

        # 3. Shared-source edges
        for src, slugs in src_index.items():
            for i, a in enumerate(slugs):
                for b in slugs[i + 1 :]:
                    if G.has_edge(a, b):
                        G.edges[a, b]["weight"] += 0.3
                        _append_relation_type(G.edges[a, b], EDGE_SHARED_SOURCE)
                    else:
                        G.add_edge(
                            a,
                            b,
                            relation=EDGE_SHARED_SOURCE,
                            relation_types=[EDGE_SHARED_SOURCE],
                            weight=0.3,
                            shared_source=src,
                        )

        return G

    # ------------------------------------------------------------------
    # Community detection
    # ------------------------------------------------------------------

    def communities(self, G: nx.Graph) -> dict[int, list[str]]:
        """Louvain community detection. Returns {cid: [slug, ...]}."""
        if G.number_of_nodes() < 3:
            return {0: list(G.nodes())}
        try:
            comms = nx.community.louvain_communities(G, seed=42, weight="weight")
            return {i: list(c) for i, c in enumerate(comms)}
        except Exception:
            # Fallback: all nodes in one community
            return {0: list(G.nodes())}

    def assign_communities(self, G: nx.Graph, communities: dict[int, list[str]]) -> None:
        """Stamp community IDs onto node attrs (in-place)."""
        for cid, slugs in communities.items():
            for slug in slugs:
                if slug in G:
                    G.nodes[slug]["community"] = cid

    # ------------------------------------------------------------------
    # God nodes
    # ------------------------------------------------------------------

    def god_nodes(self, G: nx.Graph, top_n: int = 10) -> list[dict]:
        """Return top_n highest-degree pages — the 'load-bearing' concepts."""
        degree = dict(G.degree())
        result = []
        for slug, deg in sorted(degree.items(), key=lambda x: x[1], reverse=True):
            if deg == 0:
                continue
            d = G.nodes[slug]
            result.append(
                {
                    "slug": slug,
                    "title": d.get("label", slug),
                    "type": d.get("page_type", ""),
                    "connections": deg,
                    "community": d.get("community"),
                }
            )
            if len(result) >= top_n:
                break
        return result

    # ------------------------------------------------------------------
    # Surprising connections
    # ------------------------------------------------------------------

    def surprising_connections(
        self,
        G: nx.Graph,
        communities: dict[int, list[str]],
        top_n: int = 5,
    ) -> list[dict]:
        """Cross-community wiki_link edges — non-obvious bridges between distant pages.

        Scores cross-community wikilinks by edge weight + a bonus when the two
        pages are of different types (e.g. entity ↔ concept is more surprising
        than entity ↔ entity).
        """
        node_community = {s: cid for cid, slugs in communities.items() for s in slugs}
        candidates = []

        for u, v, data in G.edges(data=True):
            cid_u = node_community.get(u)
            cid_v = node_community.get(v)
            if cid_u is None or cid_v is None or cid_u == cid_v:
                continue
            relation_types = set(data.get("relation_types") or [data.get("relation")])
            if EDGE_WIKI_LINK not in relation_types and EDGE_TYPED_RELATION not in relation_types:
                continue

            score = data.get("weight", 1.0)
            # Bonus for cross-type links (entity ↔ concept is more surprising than entity ↔ entity)
            type_u = G.nodes[u].get("page_type", "")
            type_v = G.nodes[v].get("page_type", "")
            if type_u != type_v:
                score += 1.0
            if EDGE_TYPED_RELATION in relation_types:
                score += 0.5

            candidates.append(
                {
                    "_score": score,
                    "source_slug": u,
                    "source_title": G.nodes[u].get("label", u),
                    "source_type": type_u,
                    "target_slug": v,
                    "target_title": G.nodes[v].get("label", v),
                    "target_type": type_v,
                }
            )

        candidates.sort(key=lambda x: x["_score"], reverse=True)
        for c in candidates:
            c.pop("_score")
        return candidates[:top_n]

    # ------------------------------------------------------------------
    # BFS neighborhood expansion
    # ------------------------------------------------------------------

    def bfs_neighborhood(
        self,
        G: nx.Graph,
        seed_slugs: list[str],
        depth: int = 2,
    ) -> list[str]:
        """BFS from seeds up to depth; returns all reachable slugs.

        Seeds appear first in the returned list. At each hop, higher-degree
        neighbors are visited first, so the most-connected pages are surfaced
        before peripheral ones.
        """
        seen: set[str] = set()
        visited: list[str] = []

        # Seed nodes first
        for s in seed_slugs:
            if s in G and s not in seen:
                seen.add(s)
                visited.append(s)

        frontier = [s for s in seed_slugs if s in G]

        for _ in range(depth):
            if not frontier:
                break
            next_frontier: list[str] = []
            for node in frontier:
                neighbors = sorted(
                    G.neighbors(node),
                    key=lambda n: (
                        G.edges[node, n].get("weight", 0.0),
                        G.nodes[n].get("effective_confidence", 0.0),
                        G.degree(n),
                    ),
                    reverse=True,
                )
                for neighbor in neighbors:
                    if neighbor not in seen:
                        seen.add(neighbor)
                        visited.append(neighbor)
                        next_frontier.append(neighbor)
            frontier = next_frontier

        return visited

    # ------------------------------------------------------------------
    # Shortest path
    # ------------------------------------------------------------------

    def shortest_path_length(self, G: nx.Graph, slug_a: str, slug_b: str) -> int | None:
        """Return graph distance between two pages, or None if disconnected."""
        if slug_a not in G or slug_b not in G:
            return None
        try:
            return nx.shortest_path_length(G, slug_a, slug_b)
        except nx.NetworkXNoPath:
            return None

    def shared_neighbors(self, G: nx.Graph, slug_a: str, slug_b: str) -> list[str]:
        """Return slugs of pages that are direct neighbors of both slug_a and slug_b."""
        if slug_a not in G or slug_b not in G:
            return []
        n_a = set(G.neighbors(slug_a))
        n_b = set(G.neighbors(slug_b))
        shared = n_a & n_b - {slug_a, slug_b}
        return sorted(shared, key=lambda s: G.degree(s), reverse=True)

    # ------------------------------------------------------------------
    # Suggested questions
    # ------------------------------------------------------------------

    def suggest_questions(
        self,
        G: nx.Graph,
        communities: dict[int, list[str]],
        top_n: int = 5,
    ) -> list[dict]:
        """Surface questions the wiki is uniquely positioned to answer.

        Four sources of interesting questions:
        - Bridge nodes (high betweenness)  → cross-cutting concern questions
        - Hub nodes (highest degree)       → synthesis questions
        - Isolated pages                   → gap questions
        - Surprising cross-community links → relationship questions
        """
        questions: list[dict] = []
        node_community = {s: cid for cid, slugs in communities.items() for s in slugs}

        # 1. Bridge nodes — high betweenness centrality
        if G.number_of_edges() > 0 and G.number_of_nodes() >= 4:
            betweenness = nx.betweenness_centrality(G, weight="weight")
            top_bridges = sorted(
                [(n, s) for n, s in betweenness.items() if s > 0],
                key=lambda x: x[1],
                reverse=True,
            )[:2]
            for slug, score in top_bridges:
                label = G.nodes[slug].get("label", slug)
                neighbors = list(G.neighbors(slug))
                cid = node_community.get(slug)
                other_comms = {
                    node_community.get(n) for n in neighbors if node_community.get(n) != cid
                }
                if other_comms:
                    questions.append(
                        {
                            "type": "bridge_node",
                            "question": (
                                f"How does '{label}' connect to "
                                f"{len(other_comms)} different topic cluster(s) in your wiki?"
                            ),
                            "why": f"Betweenness {score:.3f} — bridges {len(other_comms)} communities.",  # noqa: E501
                        }
                    )

        # 2. God nodes — synthesise around the most-connected pages
        for gn in self.god_nodes(G, top_n=2):
            questions.append(
                {
                    "type": "god_node",
                    "question": (
                        f"What is the central role of '{gn['title']}' across your entire knowledge base?"  # noqa: E501
                    ),
                    "why": f"God node — {gn['connections']} connections.",
                }
            )

        # 3. Isolated pages — no connections at all
        isolated = [s for s in G.nodes() if G.degree(s) == 0]
        if isolated:
            labels = [G.nodes[s].get("label", s) for s in isolated[:3]]
            questions.append(
                {
                    "type": "isolated",
                    "question": (
                        f"How do {', '.join(repr(label) for label in labels)} relate to the rest of your wiki?"  # noqa: E501
                    ),
                    "why": f"{len(isolated)} page(s) with no connections — missing wikilinks?",
                }
            )

        # 4. Surprising cross-community links
        for conn in self.surprising_connections(G, communities, top_n=2):
            questions.append(
                {
                    "type": "cross_community",
                    "question": (
                        f"What is the full relationship between "
                        f"'{conn['source_title']}' and '{conn['target_title']}'?"
                    ),
                    "why": "Cross-community wikilink — conceptually distant pages explicitly linked.",  # noqa: E501
                }
            )

        return questions[:top_n]

    # ------------------------------------------------------------------
    # Stats summary
    # ------------------------------------------------------------------

    def stats(self, G: nx.Graph, communities: dict[int, list[str]]) -> dict:
        """Return a summary dict for `sb wiki graph` display."""
        isolated = [s for s in G.nodes() if G.degree(s) == 0]
        return {
            "total_pages": G.number_of_nodes(),
            "total_edges": G.number_of_edges(),
            "num_communities": len(communities),
            "god_nodes": self.god_nodes(G, top_n=5),
            "surprising_connections": self.surprising_connections(G, communities, top_n=5),
            "suggested_questions": self.suggest_questions(G, communities, top_n=5),
            "isolated_pages": isolated,
            "relation_counts": _relation_counts(G),
        }


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def _extract_wikilinks(body: str) -> list[str]:
    """Extract all [[Link Text]] references from markdown body."""
    return re.findall(r"\[\[([^\]]+)\]\]", body)


def _typed_relation_weight(relation: str, confidence: float) -> float:
    base = {
        "depends_on": 1.4,
        "uses": 1.2,
        "caused": 1.3,
        "fixed": 1.3,
        "owns": 1.1,
        "contradicts": 1.5,
        "supersedes": 1.4,
        "mentions": 0.7,
        "related_to": 0.9,
    }.get(relation, 1.0)
    return base * max(0.25, min(confidence, 1.0))


def _append_relation_type(edge_data: dict, relation_type: str) -> None:
    relation_types = list(edge_data.get("relation_types") or [])
    if relation_type not in relation_types:
        relation_types.append(relation_type)
    edge_data["relation_types"] = relation_types


def _relation_counts(G: nx.Graph) -> dict[str, int]:
    counts: dict[str, int] = {}
    for _, _, data in G.edges(data=True):
        for relation in data.get("relation_types") or [data.get("relation")]:
            counts[relation] = counts.get(relation, 0) + 1
        for rel in data.get("typed_relations") or []:
            relation_type = rel.get("relation")
            if relation_type:
                counts[relation_type] = counts.get(relation_type, 0) + 1
    return counts
