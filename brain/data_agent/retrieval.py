"""Context retrieval pipeline for DataAgent.

Separates *data retrieval* (context pack, pyramid, dedup, token-budget merge)
from the rest of DataAgent's concerns (intent classification, SQL execution,
action suggestion, synthesis). DataAgent orchestrates these stages; this
module owns the retrieval choreography.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain, zip_longest
from pathlib import Path
from typing import Any

from brain.config import Settings
from brain.context.models import (
    ContextItem,
    ContextLayer,
    ContextPyramidResult,
    RetrievalQuery,
)
from brain.context.retriever import ContextRetriever
from brain.data_agent.intent import ClassifiedIntent
from brain.data_agent.semantic import SemanticAnalysisPlan
from brain.retrieve.passages import query_terms
from brain.state import EventLog, VectorStore


def augment_question(question: str, semantic_plan: SemanticAnalysisPlan) -> str:
    """Expand *question* with semantic hints from *semantic_plan*.

    Pure / stateless so both ContextPipeline and DataAgent's subsystem
    router can reuse it without coupling.
    """
    expansions = []
    if semantic_plan.semantic_terms:
        expansions.append("semantic terms: " + ", ".join(semantic_plan.semantic_terms[:6]))
    if semantic_plan.candidate_sources:
        expansions.append("candidate sources: " + ", ".join(semantic_plan.candidate_sources[:3]))
    if semantic_plan.grain:
        expansions.append("expected grain: " + semantic_plan.grain)
    if semantic_plan.time_window and semantic_plan.start_date and semantic_plan.end_date:
        expansions.append(
            f"time window: {semantic_plan.time_window} "
            f"({semantic_plan.start_date} to {semantic_plan.end_date})"
        )
    if not expansions:
        return question
    return question + "\n" + "\n".join(expansions)


def build_hybrid_retriever(settings: Settings, vector_store: VectorStore, top_k: int):
    """Best-effort HybridRetriever construction; returns None if unavailable."""
    try:
        from brain.retrieve import HybridRetriever

        return HybridRetriever(
            vector_store,
            settings.paths.vault,
            default_top_k=max(top_k, 5),
            default_vector_weight=settings.retrieval.vector_weight,
        )
    except Exception:
        return None


def _take_turns(*groups: list[ContextItem]) -> Iterator[ContextItem]:
    """Yield the best of each group, then the second best of each, and so on.

    Only a handful of items fit in the prompt. Listing one kind after another
    gave every place to memories as soon as there were enough of them, however
    irrelevant, and what the vault search had found never reached the model.
    """
    for round_ in zip_longest(*groups):
        yield from (item for item in round_ if item is not None)


@dataclass
class ContextPipeline:
    """Fetches, merges, and post-processes context for DataAgent.

    Stage order:
      1. ``_augment_question`` — expand the query with semantic hints
      2. ``_refined_context`` — promoted-knowledge (context pack) pass
      3. ``ContextRetriever.retrieve`` — 6-layer pyramid fallback
      4. ``_merge_context_results`` — dedup + token-budget union
      5. ``_post_process_context`` — analysis-type specific filters
    """

    settings: Settings
    event_log: EventLog
    context_retriever: ContextRetriever
    vector_store: VectorStore
    db_path: Path
    top_k: int
    token_budget: int
    hybrid_retriever: Any | None = None

    def fetch(
        self,
        question: str,
        classified: ClassifiedIntent,
        semantic_plan: SemanticAnalysisPlan,
    ) -> ContextPyramidResult:
        augmented_query = augment_question(question, semantic_plan)
        query = RetrievalQuery(
            query=augmented_query,
            intent=classified.intent.value,
            constraints={
                "uncertainty": classified.confidence < 0.70,
                "analysis_type": semantic_plan.analysis_type,
                "candidate_sources": semantic_plan.candidate_sources,
            },
            time_window=semantic_plan.time_window,
        )
        refined = self._refined_context(query=query, intent=question)
        try:
            fallback = self.context_retriever.retrieve(
                query,
                top_k=self.top_k,
                token_budget=self.token_budget,
            )
            merged = self._merge_context_results(
                primary=refined,
                fallback=fallback,
                query=query,
            )
            return self._post_process_context(merged, semantic_plan)
        except Exception:
            if refined is not None:
                return self._post_process_context(refined, semantic_plan)
            return ContextPyramidResult(
                query=query,
                items=[],
                used_tokens=0,
                token_budget=self.token_budget,
                debug={"error": "retrieval_failed"},
            )

    def _refined_context(
        self,
        *,
        query: RetrievalQuery,
        intent: str,
    ) -> ContextPyramidResult | None:
        if not self.settings.context.prefer_promoted_knowledge or self.hybrid_retriever is None:
            return None
        try:
            from brain.context_packs.service import ContextPackService

            pack = ContextPackService(
                db_path=self.db_path,
                state_dir=self.settings.paths.state_dir,
                vault_path=self.settings.paths.vault,
                retriever=self.hybrid_retriever,
                event_log=self.event_log,
                token_budget=self.token_budget,
            ).build(intent=intent, top_k=self.top_k, persist=False, include_plan=False)
        except Exception:
            return None

        memories: list[ContextItem] = []
        for item in pack.durable_facts:
            memories.append(
                ContextItem(
                    id=f"memory:{item.memory_id}",
                    type=item.category or "memory",
                    title=f"memory:{item.category}",
                    body=item.text,
                    metadata={
                        "score": item.score,
                        "evidence_refs": list(item.evidence_refs),
                        "source": "context_pack.durable_fact",
                    },
                    layer=ContextLayer.MEMORY,
                    source_uri=f"memory://{item.memory_id}",
                    hash=f"memory:{item.memory_id}",
                    created_at="",
                    updated_at="",
                )
            )
        decisions: list[ContextItem] = []
        for item in pack.prior_decisions:
            decisions.append(
                ContextItem(
                    id=f"decision:{item.decision_id}",
                    type="decision",
                    title=item.title,
                    body=item.rationale or item.title,
                    metadata={"source": "context_pack.decision"},
                    layer=ContextLayer.DECISION,
                    source_uri=item.source_path or f"decision://{item.decision_id}",
                    hash=f"decision:{item.decision_id}",
                    created_at="",
                    updated_at="",
                )
            )
        open_loops: list[ContextItem] = []
        for index, item in enumerate(pack.open_loops):
            loop_key = f"open_loop:{index}:{hash(item)}"
            open_loops.append(
                ContextItem(
                    id=loop_key,
                    type="open_loop",
                    title="open_loop",
                    body=item,
                    metadata={"source": "context_pack.open_loop"},
                    layer=ContextLayer.RUNTIME,
                    source_uri=loop_key,
                    hash=loop_key,
                    created_at="",
                    updated_at="",
                )
            )
        # ``relevant_facts`` repeats the memories above, and may hold passages that
        # the pack's own budget has trimmed from ``evidence``.
        passages: list[ContextItem] = []
        for item in [*pack.relevant_facts, *pack.evidence]:
            if item.provenance == "memory_record":
                continue
            anchor = item.anchor or item.path
            key = f"{item.path}::{anchor}::{hash(item.text)}"
            passages.append(
                ContextItem(
                    id=f"evidence:{key}",
                    type="raw_evidence",
                    title=anchor,
                    body=item.text,
                    metadata={
                        "score": item.score,
                        "path": item.path,
                        "source": "context_pack.evidence",
                    },
                    layer=ContextLayer.INSTITUTIONAL,
                    source_uri=item.path,
                    hash=key,
                    created_at="",
                    updated_at="",
                )
            )

        seen: set[str] = set()
        deduped: list[ContextItem] = []
        used_tokens = 0
        # The pack lists every open loop, whatever was asked. Those that share a word
        # with the question take their turn, and the others fill what is left.
        terms = query_terms(intent)
        on_topic = [
            loop for loop in open_loops if any(term.is_in(loop.body.lower()) for term in terms)
        ]
        off_topic = [loop for loop in open_loops if loop not in on_topic]
        for item in chain(_take_turns(memories, passages, decisions, on_topic), off_topic):
            key = f"{item.type}::{item.source_uri or item.id}::{item.body}"
            if key in seen:
                continue
            estimate = self._estimate_tokens(item.title + "\n" + item.body)
            if deduped and used_tokens + estimate > self.token_budget:
                continue
            seen.add(key)
            deduped.append(item)
            used_tokens += estimate
            if len(deduped) >= max(1, self.top_k):
                break

        return ContextPyramidResult(
            query=query,
            items=deduped,
            used_tokens=used_tokens,
            token_budget=self.token_budget,
            debug={
                "source": "context_pack_service",
                "pack_strategy": pack.pack_strategy,
                "durable_facts": len(pack.durable_facts),
                "decisions": len(pack.prior_decisions),
                "open_loops": len(pack.open_loops),
                "evidence": len(pack.evidence),
            },
        )

    def _merge_context_results(
        self,
        *,
        primary: ContextPyramidResult | None,
        fallback: ContextPyramidResult,
        query: RetrievalQuery,
    ) -> ContextPyramidResult:
        if primary is None or not primary.items:
            return fallback

        items: list[ContextItem] = []
        seen: set[str] = set()
        used_tokens = 0
        for candidate in [*primary.items, *fallback.items]:
            key = f"{candidate.type}::{candidate.source_uri or candidate.id}::{candidate.body}"
            if key in seen:
                continue
            estimate = self._estimate_tokens(candidate.title + "\n" + candidate.body)
            if items and used_tokens + estimate > self.token_budget:
                continue
            seen.add(key)
            items.append(candidate)
            used_tokens += estimate
            if len(items) >= max(1, self.top_k):
                break

        return ContextPyramidResult(
            query=query,
            items=items,
            used_tokens=used_tokens,
            token_budget=self.token_budget,
            debug={
                **fallback.debug,
                "refined_context_used": True,
                "primary_source": primary.debug.get("source"),
                "primary_pack_strategy": primary.debug.get("pack_strategy"),
                "fallback_candidate_count": fallback.debug.get("candidate_count"),
            },
        )

    def _post_process_context(
        self,
        context: ContextPyramidResult,
        semantic_plan: SemanticAnalysisPlan,
    ) -> ContextPyramidResult:
        if semantic_plan.analysis_type != "change_summary" or not context.items:
            return context

        preferred = [
            item
            for item in context.items
            if (
                (
                    item.layer.value != "INSTITUTIONAL"
                    and not str(item.source_uri or "").startswith("tests/")
                )
                or "events" in str(item.source_uri or "").lower()
                or "workflow" in str(item.source_uri or "").lower()
            )
        ]
        if not preferred:
            return context

        return ContextPyramidResult(
            query=context.query,
            items=preferred[: len(context.items)],
            used_tokens=context.used_tokens,
            token_budget=context.token_budget,
            debug={**context.debug, "post_processed_for": "change_summary"},
        )

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return max(1, len(text) // 4)
