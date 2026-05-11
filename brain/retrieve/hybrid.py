"""Hybrid retrieval combining keyword and vector search."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from brain.context_budget_hints import load_context_budget_rank_hints, rank_hint_for_source
from brain.contracts.envelopes import compute_chunk_hash
from brain.ingest.entities import extract_entities
from brain.state import VectorStore

if TYPE_CHECKING:
    from brain.ontology.service import OntologyService
    from brain.retrieve.reranker import CrossEncoderReranker

logger = logging.getLogger(__name__)


@dataclass
class SearchResult:
    """A search result with content and source information."""

    content: str
    source_path: str
    anchor: str
    heading: Optional[str]
    score: float
    source_type: str  # "vector" or "keyword"
    chunk_hash: Optional[str] = None
    quality_score: Optional[float] = None
    entities: Optional[list[str]] = None  # parsed from entities_json metadata


def _env_disabled(name: str, default: str = "1") -> bool:
    """Return True iff the env var ``name`` is set to a falsy token.

    Mirrors the convention used for ``SB_RERANKER_DEFAULT`` in ``__init__``:
    treats ``0/false/no/off`` (case-insensitive) as disabled.
    """
    val = os.environ.get(name, default).strip().lower()
    return val in {"0", "false", "no", "off"}


def _parse_entities_field(raw: object) -> list[str]:
    """Parse ``entities_json`` metadata into a lowercased list of entity strings.

    Accepts JSON-encoded list (the persisted shape) or already-decoded list.
    Returns ``[]`` for any malformed/missing value — entity-aware retrieval
    must never raise on bad metadata; it should silently degrade.
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(e).lower() for e in raw if e]
    if isinstance(raw, str):
        if not raw.strip():
            return []
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return []
        if isinstance(parsed, list):
            return [str(e).lower() for e in parsed if e]
    return []


class HybridRetriever:
    """Hybrid retriever combining vector search and keyword search."""

    def __init__(
        self,
        vector_store: VectorStore,
        vault_path: Optional[Path] = None,
        ontology_service: "OntologyService | None" = None,
        *,
        default_top_k: int = 5,
        default_vector_weight: float = 0.7,
        reranker: "CrossEncoderReranker | None" = None,
        query_expansion_enabled: bool = False,
        query_expansion_max_variants: int = 3,
        query_expansion_llm: object | None = None,
        adaptive_top_k: bool = False,
        enable_reranker_by_default: bool = True,
        entity_boost_enabled: bool | None = None,
        entity_boost_factor: float = 1.3,
        entity_expansion_enabled: bool | None = None,
        entity_expansion_discount: float = 0.7,
        entity_expansion_min_shared: int = 2,
        entity_expansion_max_seeds: int = 5,
    ):
        self.vector_store = vector_store
        self.vault_path = vault_path or Path("vault")
        self.ontology_service = ontology_service
        self.default_top_k = default_top_k
        self.default_vector_weight = default_vector_weight
        self.reranker = reranker

        if self.reranker is None and enable_reranker_by_default:
            if not _env_disabled("SB_RERANKER_DEFAULT"):
                try:
                    from brain.retrieve.reranker import CrossEncoderReranker

                    self.reranker = CrossEncoderReranker()
                except Exception:
                    logger.warning(
                        "Default reranker construction failed; continuing without reranking",
                        exc_info=True,
                    )
                    self.reranker = None
        self.query_expansion_enabled = query_expansion_enabled
        self.query_expansion_max_variants = max(0, int(query_expansion_max_variants))
        self.query_expansion_llm = query_expansion_llm
        self.adaptive_top_k = adaptive_top_k

        # Entity-aware retrieval. Constructor flag (when explicitly set) wins
        # over env; otherwise env governs the default-on behavior.
        if entity_boost_enabled is None:
            self.entity_boost_enabled = not _env_disabled("SB_ENTITY_BOOST")
        else:
            self.entity_boost_enabled = bool(entity_boost_enabled)
        if entity_expansion_enabled is None:
            self.entity_expansion_enabled = not _env_disabled("SB_ENTITY_EXPANSION")
        else:
            self.entity_expansion_enabled = bool(entity_expansion_enabled)
        self.entity_boost_factor = float(entity_boost_factor)
        self.entity_expansion_discount = float(entity_expansion_discount)
        self.entity_expansion_min_shared = max(1, int(entity_expansion_min_shared))
        self.entity_expansion_max_seeds = max(1, int(entity_expansion_max_seeds))

    @staticmethod
    def _adaptive_k(query: str, base_k: int) -> int:
        words = (query or "").strip().split()
        if not words:
            return base_k
        lowered = " ".join(words).lower()
        synth = (
            "compare" in lowered
            or "summarize" in lowered
            or "summarise" in lowered
            or "between" in lowered
            or lowered.startswith(("why ", "how "))
            or " explain " in f" {lowered} "
        )
        if synth:
            return max(base_k, 20)
        if len(words) <= 8:
            return min(base_k, 5)
        return base_k

    def keyword_search(
        self, query: str, top_k: int = 5, file_pattern: str = "*.md"
    ) -> list[SearchResult]:
        """Search using ripgrep for keyword matches."""
        results = []

        if not self.vault_path.exists():
            return results

        # Use ripgrep for fast keyword search
        try:
            # Split query into words for better matching
            words = query.lower().split()
            # Create pattern that matches any word
            pattern = "|".join(re.escape(w) for w in words if len(w) > 2)

            if not pattern:
                return results

            cmd = [
                "rg",
                "--ignore-case",
                "--max-count=3",  # Max matches per file
                "--context=2",  # Lines of context
                "--json",
                "-g",
                file_pattern,
                pattern,
                str(self.vault_path),
            ]

            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)

            if result.returncode == 0:
                results = self._parse_rg_json(result.stdout, top_k)

        except (subprocess.TimeoutExpired, FileNotFoundError):
            # Fallback to simple grep if rg not available
            results = self._fallback_search(query, top_k, file_pattern=file_pattern)

        return results

    def _parse_rg_json(self, output: str, top_k: int) -> list[SearchResult]:
        """Parse ripgrep JSON output."""
        import json

        results = []
        current_file = None
        context_buffer = []

        for line in output.strip().split("\n"):
            if not line:
                continue
            try:
                data = json.loads(line)
                msg_type = data.get("type")

                if msg_type == "begin":
                    if context_buffer and current_file:
                        # Flush previous result
                        content = "\n".join(context_buffer)
                        results.append(
                            SearchResult(
                                content=content,
                                source_path=current_file,
                                anchor=current_file,
                                heading=None,
                                score=0.5,  # Default score for keyword matches
                                source_type="keyword",
                                chunk_hash=compute_chunk_hash(current_file, content),
                            )
                        )
                    current_file = data["data"]["path"]["text"]
                    context_buffer = []

                elif msg_type == "match":
                    line_text = data["data"]["lines"]["text"].strip()
                    context_buffer.append(line_text)

                elif msg_type == "context":
                    line_text = data["data"]["lines"]["text"].strip()
                    context_buffer.append(line_text)

            except json.JSONDecodeError:
                continue

        # Flush last result
        if context_buffer and current_file:
            content = "\n".join(context_buffer)
            results.append(
                SearchResult(
                    content=content,
                    source_path=current_file,
                    anchor=current_file,
                    heading=None,
                    score=0.5,
                    source_type="keyword",
                    chunk_hash=compute_chunk_hash(current_file, content),
                )
            )

        return results[:top_k]

    def _fallback_search(
        self,
        query: str,
        top_k: int,
        *,
        file_pattern: str = "*.md",
    ) -> list[SearchResult]:
        """Simple fallback search without ripgrep."""
        results = []
        words = query.lower().split()

        for md_file in self.vault_path.rglob(file_pattern or "*"):
            if not md_file.is_file():
                continue
            try:
                content = md_file.read_text(encoding="utf-8")
                content_lower = content.lower()

                # Check if any query word is in the file
                matches = sum(1 for w in words if w in content_lower and len(w) > 2)
                if matches > 0:
                    # Extract a snippet around the first match
                    for word in words:
                        if len(word) > 2:
                            idx = content_lower.find(word)
                            if idx >= 0:
                                start = max(0, idx - 100)
                                end = min(len(content), idx + 200)
                                snippet = content[start:end]
                                results.append(
                                    SearchResult(
                                        content=snippet,
                                        source_path=str(md_file),
                                        anchor=str(md_file),
                                        heading=None,
                                        score=matches / len(words),
                                        source_type="keyword",
                                        chunk_hash=compute_chunk_hash(str(md_file), snippet),
                                    )
                                )
                                break

            except Exception:
                continue

        # Sort by score and limit
        results.sort(key=lambda x: x.score, reverse=True)
        return results[:top_k]

    def vector_search(self, query: str, top_k: int = 5) -> list[SearchResult]:
        """Search using vector embeddings."""
        import time as _time

        _t0 = _time.monotonic()
        results = self.vector_store.search(query, top_k=top_k)

        # Record latency to Prometheus — best-effort, never blocks search.
        # Backend label is the active vector store class name (chroma /
        # in-memory fallback for the vault store today; LanceDB powers the
        # memory semantic_index, not this hybrid path).
        try:
            from brain.serve.metrics import record_vector_search

            backend_label = (
                type(self.vector_store).__name__.replace("VectorStore", "").lower()
                or "vector_store"
            )
            record_vector_search(backend_label, _time.monotonic() - _t0)
        except Exception:  # noqa: BLE001
            pass

        return [
            SearchResult(
                content=r["content"],
                source_path=r["metadata"]["source_path"],
                anchor=r["metadata"]["anchor"],
                heading=r["metadata"].get("heading"),
                score=r["score"],
                source_type="vector",
                chunk_hash=r["metadata"].get("chunk_hash"),
                quality_score=r["metadata"].get("quality_score"),
                entities=_parse_entities_field(r["metadata"].get("entities_json")),
            )
            for r in results
        ]

    def search(
        self, query: str, top_k: int | None = None, vector_weight: float | None = None
    ) -> list[SearchResult]:
        """
        Hybrid search combining vector and keyword results.

        Supports inline filter DSL (date ranges, file globs, term exclusion)
        and optional cross-encoder reranking after fusion.

        Args:
            query: The search query (may contain filter DSL syntax)
            top_k: Number of results to return
            vector_weight: Weight for vector results (0-1), keyword weight = 1 - vector_weight
        """
        from brain.retrieve.query_parser import apply_filters, parse_query

        effective_top_k = top_k if top_k is not None else self.default_top_k
        if self.adaptive_top_k:
            effective_top_k = self._adaptive_k(query, effective_top_k)
        effective_vector_weight = (
            vector_weight if vector_weight is not None else self.default_vector_weight
        )

        parsed = parse_query(query)
        effective_query = parsed.text or query

        if self.ontology_service is not None:
            try:
                exps = self.ontology_service.expand_query_terms(effective_query, max_expansions=5)
                if exps:
                    effective_query = effective_query + " " + " ".join(exps)
            except Exception:
                pass

        candidate_pool = effective_top_k * (4 if self.reranker else 2)

        # Optional paraphrase expansion: search each variant separately, then
        # max-merge per content-key to keep best score across phrasings.
        variants: list[str] = [effective_query]
        if (
            self.query_expansion_enabled
            and self.query_expansion_max_variants > 0
            and len(effective_query.split()) > 4
        ):
            from brain.retrieve.query_expansion import expand_query

            variants = expand_query(
                effective_query,
                n_variants=self.query_expansion_max_variants,
                llm_provider=self.query_expansion_llm,
            )

        vector_results: list[SearchResult] = []
        seen_vec: set[str] = set()
        for v in variants:
            try:
                for r in self.vector_search(v, top_k=candidate_pool):
                    key = r.content[:100]
                    if key in seen_vec:
                        continue
                    seen_vec.add(key)
                    vector_results.append(r)
            except Exception:
                continue
        keyword_results = self.keyword_search(effective_query, top_k=candidate_pool)

        # Merge and deduplicate
        seen_content: set[str] = set()
        merged: list[SearchResult] = []

        for result in vector_results:
            content_key = result.content[:100]
            if content_key not in seen_content:
                result.score *= effective_vector_weight
                merged.append(result)
                seen_content.add(content_key)

        keyword_weight = 1 - effective_vector_weight
        for result in keyword_results:
            content_key = result.content[:100]
            if content_key not in seen_content:
                result.score *= keyword_weight
                merged.append(result)
                seen_content.add(content_key)

        # Apply query filter DSL predicates
        if parsed.has_filters:
            merged = apply_filters(parsed, merged)

        hints_payload = load_context_budget_rank_hints()
        if hints_payload.get("hints"):
            adjusted: list[SearchResult] = []
            for result in merged:
                hint = rank_hint_for_source(result.source_path, hints_payload)
                if hint is None:
                    adjusted.append(result)
                    continue
                if str(hint.get("action") or "") == "exclude":
                    continue
                result.score *= float(hint.get("weight") or 1.0)
                adjusted.append(result)
            merged = adjusted

        # Sort by score
        merged.sort(key=lambda x: x.score, reverse=True)

        # Entity-aware retrieval: boost chunks whose persisted entities
        # overlap with entities mentioned in the query, then optionally
        # expand the result set with chunks that share entities with the
        # current top seeds. Both run after fusion (so they see the merged
        # ranking) but before reranking (so the cross-encoder can validate
        # whatever entity expansion brought in).
        if self.entity_boost_enabled:
            merged = self._apply_entity_boost(parsed.text or query, merged)
        if self.entity_expansion_enabled:
            merged = self._expand_via_entities(merged, top_k=effective_top_k)
        if self.entity_boost_enabled or self.entity_expansion_enabled:
            merged.sort(key=lambda x: x.score, reverse=True)

        # Cross-encoder reranking (if enabled)
        if self.reranker and merged:
            try:
                search_text = parsed.text or query
                merged = self.reranker.rerank(search_text, merged, top_k=effective_top_k)
            except Exception:
                logger.warning("Reranker failed; using fusion scores", exc_info=True)
                merged = merged[:effective_top_k]
        else:
            merged = merged[:effective_top_k]

        return merged

    def _apply_entity_boost(self, query: str, results: list[SearchResult]) -> list[SearchResult]:
        """Multiply scores of results whose entities overlap with query entities.

        The boost factor is applied once per result regardless of how many
        entities overlap — the goal is to bias toward entity-relevant chunks,
        not to compound the boost. Returns a new list with mutated scores
        on the same objects (results are mutated in place — same convention
        used elsewhere in ``search``).
        """
        if not results or not query:
            return results
        try:
            query_entities_raw = extract_entities(query)
        except Exception:
            logger.debug("Entity extraction on query failed", exc_info=True)
            return results
        query_entities = {e.lower() for e in query_entities_raw if e}
        if not query_entities:
            return results
        for r in results:
            ents = r.entities or []
            if not ents:
                continue
            chunk_set = {e.lower() for e in ents if e}
            if chunk_set & query_entities:
                r.score *= self.entity_boost_factor
        return results

    def _expand_via_entities(self, results: list[SearchResult], top_k: int) -> list[SearchResult]:
        """Add chunks that share ``min_shared`` entities with the top seeds.

        BFS depth-1: only the seed chunks (current top results) are explored;
        their neighbors are added once, never expanded further. Each newly
        added chunk is scored at ``discount * seed_score`` of the seed it
        matched. If multiple seeds match, the highest resulting score wins.

        Implementation: gather candidates via a vector search over a query
        composed of the union of seed entities, then keep only candidates
        that share at least ``min_shared`` entities with at least one seed.
        Existing results (by content key) are not duplicated; their scores
        are not changed by expansion.
        """
        if not results:
            return results
        seeds = [r for r in results[: self.entity_expansion_max_seeds] if r.entities]
        if not seeds:
            return results

        # Collect a flat union of seed entities (preserving order, dedup)
        seen_ent: set[str] = set()
        seed_entity_union: list[str] = []
        for s in seeds:
            for e in s.entities or []:
                el = e.lower()
                if el and el not in seen_ent:
                    seen_ent.add(el)
                    seed_entity_union.append(el)
        if not seed_entity_union:
            return results

        # Build the existing-content guard once.
        existing_keys: set[str] = {r.content[:100] for r in results}

        # Use the entity union as a vector query — this surfaces additional
        # chunks that mention overlapping entities even if the original
        # query phrasing missed them.
        candidate_pool = max(top_k * 2, 10)
        try:
            candidates = self.vector_search(" ".join(seed_entity_union[:12]), top_k=candidate_pool)
        except Exception:
            logger.debug("Entity expansion vector_search failed", exc_info=True)
            return results

        added: list[SearchResult] = []
        for cand in candidates:
            content_key = cand.content[:100]
            if content_key in existing_keys:
                continue
            cand_set = {e.lower() for e in (cand.entities or []) if e}
            if not cand_set:
                continue
            best_seed_score: float | None = None
            for seed in seeds:
                seed_set = {e.lower() for e in (seed.entities or []) if e}
                shared = cand_set & seed_set
                if len(shared) < self.entity_expansion_min_shared:
                    continue
                if best_seed_score is None or seed.score > best_seed_score:
                    best_seed_score = seed.score
            if best_seed_score is None:
                continue
            cand.score = best_seed_score * self.entity_expansion_discount
            cand.source_type = "entity_expansion"
            added.append(cand)
            existing_keys.add(content_key)

        if added:
            results = results + added
        return results

    def search_with_context(
        self,
        query: str,
        context_messages: list[dict[str, str]] | None = None,
        top_k: int | None = None,
        vector_weight: float | None = None,
        context_boost: float = 0.1,
    ) -> list[SearchResult]:
        """
        Search with conversation context awareness.

        Extracts additional keywords from recent context to improve retrieval.

        Args:
            query: The primary search query
            context_messages: Recent conversation messages for context
            top_k: Number of results to return
            vector_weight: Weight for vector results
            context_boost: Score boost for results matching context keywords
        """
        # Start with base search
        effective_top_k = top_k if top_k is not None else self.default_top_k
        results = self.search(query, top_k=effective_top_k * 2, vector_weight=vector_weight)

        if not context_messages:
            return results[:effective_top_k]

        # Extract keywords from context
        context_keywords = self._extract_context_keywords(context_messages)

        if not context_keywords:
            return results[:effective_top_k]

        # Boost results that match context keywords
        for result in results:
            content_lower = result.content.lower()
            matches = sum(1 for kw in context_keywords if kw in content_lower)
            if matches > 0:
                boost = context_boost * min(matches, 3)  # Cap boost
                result.score *= 1 + boost

        # Re-sort and return
        results.sort(key=lambda x: x.score, reverse=True)
        return results[:effective_top_k]

    def _extract_context_keywords(
        self,
        messages: list[dict[str, str]],
        max_keywords: int = 10,
    ) -> set[str]:
        """Extract relevant keywords from conversation context."""
        import re

        keywords: set[str] = set()
        stopwords = {
            "the",
            "a",
            "an",
            "is",
            "are",
            "was",
            "were",
            "be",
            "been",
            "being",
            "have",
            "has",
            "had",
            "do",
            "does",
            "did",
            "will",
            "would",
            "could",
            "should",
            "may",
            "might",
            "must",
            "can",
            "this",
            "that",
            "these",
            "those",
            "i",
            "you",
            "he",
            "she",
            "it",
            "we",
            "they",
            "what",
            "which",
            "who",
            "when",
            "where",
            "why",
            "how",
            "all",
            "each",
            "every",
            "both",
            "few",
            "more",
            "most",
            "other",
            "some",
            "such",
            "no",
            "not",
            "only",
            "own",
            "same",
            "so",
            "than",
            "too",
            "very",
            "just",
            "also",
            "now",
        }

        for msg in messages[-5:]:  # Only look at recent messages
            content = msg.get("content", "")
            if not content:
                continue

            # Extract words (3+ chars, alphanumeric)
            words = re.findall(r"\b[a-zA-Z]{3,}\b", content.lower())
            for word in words:
                if word not in stopwords and len(word) <= 30:
                    keywords.add(word)

            # Extract potential named entities (capitalized words)
            entities = re.findall(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b", content)
            for entity in entities:
                keywords.add(entity.lower())

            if len(keywords) >= max_keywords:
                break

        return keywords
