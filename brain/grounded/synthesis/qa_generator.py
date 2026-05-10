"""Corpus-grounded QA pair generation."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from brain.eval import generate_with_prompt
from brain.grounded.evals.tasks import EvalTask, Nugget, TaskFamily
from brain.grounded.retrieval.contracts import RetrievalRequest
from brain.grounded.tools.vector_search import GroundedVectorSearch
from brain.prompts import PromptStore

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


class SyntheticQA(BaseModel):
    question: str
    answer: str
    task_family: str = "entity_search"
    nuggets: list[Nugget] = Field(default_factory=list)
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    corpus_id: str = "default"
    source_paths: list[str] = Field(default_factory=list)
    content_hash: str = ""

    def to_eval_task(self) -> EvalTask:
        return EvalTask(
            id=f"synth_{hashlib.sha256(self.question.encode()).hexdigest()[:12]}",
            corpus_id=self.corpus_id,
            task_family=TaskFamily(self.task_family),
            prompt=self.question,
            reference_answer=self.answer,
            nuggets=self.nuggets,
            expected_evidence_ids=self.evidence_chunk_ids,
        )


class QAGenerator:
    """Generate grounded QA pairs from corpus exploration.

    Uses retrieval to find evidence, then optionally an LLM to generate
    questions grounded in the evidence.
    """

    def __init__(
        self,
        *,
        search_tool: GroundedVectorSearch | None = None,
        provider_name: str | None = None,
        model: str | None = None,
        persist_dir: Path | None = None,
        event_log: Any | None = None,
    ):
        self.search_tool = search_tool or GroundedVectorSearch(persist_dir=persist_dir)
        self.provider_name = provider_name
        self.model = model
        self._provider: Any = None
        self._event_log = event_log

    def _get_provider(self) -> Any:
        if self._provider is not None:
            return self._provider
        if self.provider_name is None:
            return None
        from brain.providers import make_provider

        self._provider = make_provider(self.provider_name, self.model)
        return self._provider

    def generate_from_seed(
        self,
        seed_query: str,
        *,
        corpus_id: str = "default",
        top_k: int = 5,
        task_family: str = "entity_search",
    ) -> SyntheticQA | None:
        """Generate a QA pair from a seed query by retrieving evidence."""
        response = self.search_tool.search(
            RetrievalRequest(corpus_id=corpus_id, query=seed_query, top_k=top_k)
        )

        if not response.chunks:
            return None

        evidence_text = response.text_block()
        chunk_ids = response.chunk_ids()
        source_paths = response.source_paths()

        provider = self._get_provider()
        if provider is not None:
            qa = self._llm_generate(seed_query, evidence_text, task_family)
            if qa:
                qa.evidence_chunk_ids = chunk_ids
                qa.corpus_id = corpus_id
                qa.source_paths = source_paths
                qa.content_hash = hashlib.sha256((qa.question + qa.answer).encode()).hexdigest()[
                    :16
                ]
                return qa

        # Deterministic fallback
        question = f"What does the corpus say about: {seed_query}?"
        answer_parts = [f"[{cid}]" for cid in chunk_ids]
        answer = f"Based on evidence from {', '.join(answer_parts)}: {evidence_text[:500]}"
        content_hash = hashlib.sha256((question + answer).encode()).hexdigest()[:16]

        return SyntheticQA(
            question=question,
            answer=answer,
            task_family=task_family,
            evidence_chunk_ids=chunk_ids,
            corpus_id=corpus_id,
            source_paths=source_paths,
            content_hash=content_hash,
            nuggets=[
                Nugget(nugget_id=f"n_{cid[:8]}", text=cid, importance=1.0) for cid in chunk_ids[:3]
            ],
        )

    def _llm_generate(self, seed: str, evidence: str, task_family: str) -> SyntheticQA | None:
        provider = self._get_provider()
        if provider is None:
            return None

        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="grounded.qa_generate",
                variables={
                    "evidence": evidence[:4000],
                    "seed": seed,
                    "task_family": task_family,
                },
                tools=[],
                timeout_s=30,
                request_text=seed,
                context_text=evidence[:4000],
                callsite="grounded.qa_generate",
                event_log=self._event_log,
            )
            data = json.loads(runtime.result.text)
            nuggets = [
                Nugget(nugget_id=f"n_{i}", text=n.get("text", ""), importance=1.0)
                for i, n in enumerate(data.get("nuggets", []))
            ]
            return SyntheticQA(
                question=data["question"],
                answer=data["answer"],
                task_family=task_family,
                nuggets=nuggets,
            )
        except Exception:
            logger.debug("LLM QA generation failed, using fallback", exc_info=True)
            return None
