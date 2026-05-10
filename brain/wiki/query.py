"""WikiQuerier — answers questions from wiki pages, optionally filing answers back.

Retrieval reuses the SecondBrain memory layer primitives:

- ``adaptive_lexical_score`` (``brain.memory.scoring``) normalizes raw lexical
  scores into ``[0, 1]`` with a query-length-aware sigmoid, so 1-term and
  10-term questions blend on the same scale.
- ``rrf_fuse`` (``brain.memory.scoring``) replaces the previous hardcoded
  ``0.52*lex + 0.28*sem + 0.20*lifecycle`` blend. Reciprocal Rank Fusion is
  robust to retriever score-scale differences and is the canonical fusion
  used elsewhere in the memory layer.
- ``content_hash`` (``brain.memory``) keys a per-instance embedding cache, so
  repeat queries do not re-encode unchanged pages.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from brain.memory import content_hash, cosine_similarity
from brain.memory.scoring import adaptive_lexical_score, rrf_fuse
from brain.providers.base import LLMProvider
from brain.providers.embedding_factory import build_embedding_backend

from .graph import WikiGraph
from .index import WikiIndex
from .models import WikiPage, WikiPageType, WikiQueryResult, WikiRelationship, clamp_score
from .prompts import ANSWER_FROM_WIKI, GENERATE_ANSWER_PAGE, WIKI_SYSTEM
from .service import WikiService

# Max wiki pages to read per query
_MAX_PAGES_TO_READ = 8
# Max chars per wiki page sent to the LLM
_MAX_PAGE_CHARS = 3_000
# Min pages needed before graph expansion is attempted
_GRAPH_EXPANSION_MIN_PAGES = 5
# How many top lexical/semantic matches seed graph traversal
_MAX_SEED_PAGES = 4
# RRF weights for [lexical, semantic, lifecycle, chunk] retrievers. Lexical
# leads because page titles/tags are highly discriminative on small corpora;
# semantic adds recall for paraphrased questions; lifecycle is a soft
# tie-breaker; chunk-level FTS (via WikiMemoryBridge) catches inside-page
# hits that page-level scoring dilutes. Chunk weight is high because chunk
# hits are precise — when present, they are usually the right answer.
_RRF_WEIGHTS = [1.4, 1.0, 0.45, 1.2]
_RRF_WEIGHTS_NO_CHUNK = [1.4, 1.0, 0.45]
# Top-k for chunk-level FTS — pulled large enough to give RRF a meaningful
# rank list even when several chunks belong to the same page.
_CHUNK_SEARCH_TOPK = 24


class WikiQuerier:
    """Searches the wiki and answers questions using hybrid retrieval + LLM synthesis."""

    def __init__(
        self,
        service: WikiService,
        index: WikiIndex,
        provider: LLMProvider,
    ) -> None:
        self._svc = service
        self._idx = index
        self._provider = provider
        self._embedding_backend: Any | None = None
        # Per-instance embedding cache: { (slug, content_hash): vector }.
        # Keyed on content_hash(_page_embedding_text(page)) so any body/tag
        # edit naturally invalidates without explicit cache busting — the
        # cache key just stops matching. Stale entries are pruned lazily
        # once a query confirms the live page hashes.
        self._embed_cache: dict[tuple[str, str], list[float]] = {}

    def query(self, question: str, file_answer: bool = False) -> WikiQueryResult:
        """Answer a question from the wiki."""
        ranked_slugs = self._find_relevant_pages(question)

        pages_read: list[WikiPage] = []
        for slug in ranked_slugs[:_MAX_PAGES_TO_READ]:
            page = self._svc.read(slug)
            if page:
                pages_read.append(page)

        if not pages_read:
            return WikiQueryResult(
                question=question,
                answer="No relevant wiki pages found. Try ingesting some sources first.",
                pages_consulted=[],
                confidence=0.0,
            )

        wiki_context = "\n\n---\n\n".join(_render_page_context(page) for page in pages_read)
        prompt = ANSWER_FROM_WIKI.format(question=question, wiki_context=wiki_context)
        result = self._provider.generate(
            messages=[{"role": "user", "content": WIKI_SYSTEM + "\n\n" + prompt}],
            tools=[],
            tool_choice="none",
            timeout_s=90,
        )
        answer = result.text.strip()
        consulted_slugs = [page.slug for page in pages_read]
        answer_confidence = clamp_score(
            sum(page.effective_confidence() for page in pages_read) / max(len(pages_read), 1)
        )

        for slug in consulted_slugs:
            self._svc.touch(slug)

        filed_as: str | None = None
        if file_answer:
            filed_as = self._file_answer(question, answer, pages_read, answer_confidence)
            all_pages = list(self._svc.all_pages())
            self._idx.rebuild(all_pages)
            self._idx.append_log(
                "query-filed",
                question[:80],
                extra_lines=[
                    f"- Filed as: {filed_as}",
                    f"- Pages consulted: {', '.join(consulted_slugs)}",
                    f"- Confidence: {answer_confidence:.2f}",
                ],
            )
        else:
            self._idx.append_log(
                "query",
                question[:80],
                extra_lines=[
                    f"- Pages consulted: {', '.join(consulted_slugs)}",
                    f"- Confidence: {answer_confidence:.2f}",
                ],
            )

        return WikiQueryResult(
            question=question,
            answer=answer,
            pages_consulted=consulted_slugs,
            filed_as=filed_as,
            confidence=answer_confidence,
        )

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    def _find_relevant_pages(self, question: str) -> list[str]:
        all_pages = list(self._svc.all_pages())
        if not all_pages:
            return []

        now = datetime.now(tz=timezone.utc)
        lexical_scores = self._lexical_scores(question, all_pages)
        semantic_scores = self._semantic_scores(question, all_pages)
        lifecycle_scores = {p.slug: _lifecycle_score(p, now) for p in all_pages}

        # Normalize lexical via the memory-layer sigmoid (query-length-aware)
        # so it is comparable to semantic [0,1] scores in any downstream
        # consumer that wants point scores rather than ranks.
        normalized_lexical = {
            slug: adaptive_lexical_score(raw, question) for slug, raw in lexical_scores.items()
        }

        # Build three rank lists for RRF. Each list is sorted descending by
        # its retriever's score; ties broken by slug for determinism.
        def _ranked(scores: dict[str, float]) -> list[str]:
            return [
                slug
                for slug, score in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
                if score > 0
            ]

        chunk_scores = self._chunk_scores(question)

        rank_lists = [
            _ranked(normalized_lexical),
            _ranked(semantic_scores),
            _ranked(lifecycle_scores),
        ]
        weights = list(_RRF_WEIGHTS_NO_CHUNK)
        if chunk_scores:
            rank_lists.append(_ranked(chunk_scores))
            weights = list(_RRF_WEIGHTS)
        fused = dict(rrf_fuse(rank_lists, weights=weights))

        # Seed graph traversal from the top fused pages, then add a small
        # post-fusion bonus to BFS-reached neighbors so the graph layer
        # supplements (not overrides) the primary retrievers.
        seed_slugs = [
            slug for slug, _ in sorted(fused.items(), key=lambda kv: kv[1], reverse=True)
        ][:_MAX_SEED_PAGES]

        if len(all_pages) >= _GRAPH_EXPANSION_MIN_PAGES and seed_slugs:
            try:
                wg = WikiGraph(self._svc)
                G = wg.build()
                expanded = wg.bfs_neighborhood(G, seed_slugs, depth=2)
                # Calibrate the bonus to the same magnitude as a mid-table
                # RRF score (1/(k+rank) with k=60, rank ~10 → ~0.014) so it
                # nudges rather than dominates.
                for idx, slug in enumerate(expanded):
                    path_bonus = max(0.0, 0.014 - (idx * 0.0011))
                    node_bonus = 0.004 * float(G.nodes[slug].get("effective_confidence", 0.0))
                    fused[slug] = fused.get(slug, 0.0) + path_bonus + node_bonus
            except Exception:
                pass

        ranked = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
        if any(score > 0 for _, score in ranked):
            return [slug for slug, score in ranked if score > 0][: max(_MAX_PAGES_TO_READ * 2, 12)]

        pages = sorted(all_pages, key=lambda p: p.updated_at, reverse=True)
        return [p.slug for p in pages[:_MAX_PAGES_TO_READ]]

    def _lexical_scores(self, question: str, pages: list[WikiPage]) -> dict[str, float]:
        question_terms = _tokenise(question)
        if not question_terms:
            return {}

        corpus_terms: dict[str, set[str]] = {}
        for page in pages:
            terms = set(
                _tokenise(
                    " ".join(
                        [
                            page.title,
                            " ".join(page.tags),
                            _relationship_text(page.relationships),
                            page.body[:1200],
                        ]
                    )
                )
            )
            corpus_terms[page.slug] = terms

        doc_freq = Counter()
        for terms in corpus_terms.values():
            for term in terms:
                doc_freq[term] += 1

        total_docs = max(len(pages), 1)
        scores: dict[str, float] = {}
        q_lower = question.lower()
        for page in pages:
            title_terms = _tokenise(page.title)
            tag_terms = _tokenise(" ".join(page.tags))
            relation_terms = _tokenise(_relationship_text(page.relationships))
            body_terms = _tokenise(page.body[:1400])
            body_counts = Counter(body_terms)

            score = 0.0
            if q_lower in page.title.lower():
                score += 4.0
            for term in question_terms:
                idf = math.log((total_docs + 1.0) / (doc_freq.get(term, 0) + 0.5)) + 1.0
                if term in title_terms:
                    score += 2.8 * idf
                elif any(term in token for token in title_terms):
                    score += 1.4 * idf
                if term in tag_terms:
                    score += 2.0 * idf
                if term in relation_terms:
                    score += 1.8 * idf
                if body_counts.get(term):
                    score += min(body_counts[term], 3) * 0.75 * idf
            scores[page.slug] = score
        return scores

    def _chunk_scores(self, question: str) -> dict[str, float]:
        """Pull sub-page chunk hits from the memory bridge (if attached)."""
        bridge = getattr(self._svc, "memory_bridge", None)
        if bridge is None:
            return {}
        try:
            return bridge.search_chunks(question, top_k=_CHUNK_SEARCH_TOPK)
        except Exception:
            return {}

    def _semantic_scores(self, question: str, pages: list[WikiPage]) -> dict[str, float]:
        if not pages or not question.strip():
            return {}
        try:
            backend = self._get_embedding_backend()

            # Resolve cache hits/misses for page vectors.
            page_keys: list[tuple[str, str]] = []
            page_texts: list[str] = []
            misses: list[int] = []
            for idx, page in enumerate(pages):
                text = _page_embedding_text(page)
                key = (page.slug, content_hash(text))
                page_keys.append(key)
                page_texts.append(text)
                if key not in self._embed_cache:
                    misses.append(idx)

            # Encode question + only the missing pages.
            to_encode = [question, *(page_texts[i] for i in misses)]
            vectors = backend.encode(to_encode)
            if not vectors or len(vectors) != len(to_encode):
                return {}
            query_vec = vectors[0]
            for slot, miss_idx in enumerate(misses):
                self._embed_cache[page_keys[miss_idx]] = vectors[slot + 1]

            scores: dict[str, float] = {}
            for idx, page in enumerate(pages):
                vec = self._embed_cache.get(page_keys[idx])
                if vec is None:
                    continue
                scores[page.slug] = max(0.0, cosine_similarity(query_vec, vec))

            # Lazy prune: drop entries for slugs whose live page hash no
            # longer matches anything in this query — keeps the cache from
            # growing unbounded across long sessions of edits.
            self._prune_stale_cache_entries(set(page_keys))
            return scores
        except Exception:
            return {}

    def _prune_stale_cache_entries(self, live_keys: set[tuple[str, str]]) -> None:
        if len(self._embed_cache) <= len(live_keys) * 2:
            return
        live_slugs = {slug for slug, _ in live_keys}
        for key in list(self._embed_cache.keys()):
            slug, _hash = key
            # Drop entries whose slug is in the current query but with a
            # different hash (= page was edited). Untouched slugs are left
            # alone so callers querying disjoint slices keep their cache.
            if slug in live_slugs and key not in live_keys:
                del self._embed_cache[key]

    def _get_embedding_backend(self) -> Any:
        if self._embedding_backend is None:
            self._embedding_backend = build_embedding_backend(hash_dim=128)
        return self._embedding_backend

    # ------------------------------------------------------------------
    # File answer back into the wiki
    # ------------------------------------------------------------------

    def _file_answer(
        self,
        question: str,
        answer: str,
        consulted: list[WikiPage],
        confidence: float,
    ) -> str:
        date = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
        pages_str = ", ".join(f"[[{page.title}]]" for page in consulted)
        prompt = GENERATE_ANSWER_PAGE.format(
            question=question,
            answer=answer,
            pages=pages_str,
            date=date,
        )
        result = self._provider.generate(
            messages=[{"role": "user", "content": WIKI_SYSTEM + "\n\n" + prompt}],
            tools=[],
            tool_choice="none",
            timeout_s=60,
        )
        body = result.text.strip()
        relationships = [
            WikiRelationship(
                target_slug=page.slug,
                target_title=page.title,
                relation="answers_from",
                confidence=page.effective_confidence(),
                evidence_count=max(page.evidence_count, 1),
                last_confirmed_at=page.updated_at,
                source_refs=list(page.sources),
            )
            for page in consulted
        ]
        page = self._svc.create(
            question[:80],
            WikiPageType.ANSWER,
            body,
            tags=["answer"],
            sources=[page.slug for page in consulted],
            confidence=confidence,
            relationships=relationships,
        )
        return page.slug


def _render_page_context(page: WikiPage) -> str:
    relations = [
        f"- {rel.relation}: [[{rel.target_title}]] (confidence {rel.confidence:.2f})"
        for rel in page.relationships[:8]
    ]
    relation_block = "\n".join(relations) if relations else "- none"
    return (
        f"### {page.title} (slug: {page.slug})\n"
        f"- type: {page.page_type.value}\n"
        f"- confidence: {page.effective_confidence():.2f}\n"
        f"- quality: {page.quality_score:.2f}\n"
        f"- tags: {', '.join(page.tags) or 'none'}\n"
        f"- relationships:\n{relation_block}\n\n"
        f"{page.body[:_MAX_PAGE_CHARS]}"
    )


def _page_embedding_text(page: WikiPage) -> str:
    return "\n".join(
        [
            page.title,
            " ".join(page.tags),
            _relationship_text(page.relationships),
            page.body[:1200],
        ]
    )


def _relationship_text(relationships: list[WikiRelationship]) -> str:
    return " ".join(f"{rel.relation.replace('_', ' ')} {rel.target_title}" for rel in relationships)


def _lifecycle_score(page: WikiPage, now: datetime) -> float:
    confidence = page.effective_confidence(now)
    freshness = 0.2 if page.is_stale(now) else 1.0
    access = min(page.access_count, 10) / 10.0
    superseded_penalty = 0.35 if page.is_superseded() else 1.0
    return clamp_score(
        ((0.5 * confidence) + (0.2 * freshness) + (0.2 * page.quality_score) + (0.1 * access))
        * superseded_penalty
    )


def _tokenise(text: str) -> list[str]:
    """Simple lowercase token list, stripping stop words."""
    _STOP = {
        "a",
        "an",
        "the",
        "is",
        "in",
        "on",
        "at",
        "to",
        "of",
        "and",
        "or",
        "for",
        "with",
        "what",
        "how",
        "why",
        "when",
        "where",
        "does",
        "do",
        "did",
        "are",
        "was",
        "were",
        "from",
        "into",
        "about",
    }
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return [t for t in tokens if t not in _STOP and len(t) > 2]
