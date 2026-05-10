"""Grounded reasoning environment — orchestrates the multi-step loop."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from brain.grounded.harness.lifecycle import LifecycleHook
from brain.grounded.harness.strategy import DefaultStrategy, GroundedStrategy
from brain.grounded.harness.trajectory import (
    Citation,
    RetrievalEvent,
    StepKind,
    Trajectory,
)
from brain.grounded.retrieval.contracts import RetrievalRequest, RetrievalResponse
from brain.grounded.tools.vector_search import GroundedVectorSearch

logger = logging.getLogger(__name__)


class GroundedEnvironment:
    """Controlled environment for retrieval-first grounded reasoning.

    Supports: think -> retrieve -> observe -> think -> answer loop.
    Shared across collection, eval, and serving modes.
    """

    def __init__(
        self,
        *,
        search_tool: GroundedVectorSearch | None = None,
        strategy: GroundedStrategy | None = None,
        plugins: list[LifecycleHook] | None = None,
        max_steps: int = 10,
        corpus_id: str = "default",
        persist_dir: Path | None = None,
        enforce_citations: bool = True,
        min_citations: int = 1,
    ):
        self.search_tool = search_tool or GroundedVectorSearch(persist_dir=persist_dir)
        self.strategy = strategy or DefaultStrategy()
        self.plugins = list(plugins or [])
        self.max_steps = max_steps
        self.corpus_id = corpus_id

        if enforce_citations and not any(
            getattr(p, "name", None) == "citation_enforcement" for p in self.plugins
        ):
            from brain.grounded.plugins.citations import CitationEnforcementPlugin

            self.plugins.append(CitationEnforcementPlugin(strict=True, min_citations=min_citations))

    def run(
        self,
        prompt: str,
        *,
        think_fn: Any | None = None,
        answer_fn: Any | None = None,
        model_id: str = "",
        provider: str = "",
        task_family: str = "",
        top_k: int = 5,
        token_budget: int = 0,
    ) -> Trajectory:
        """Execute a full grounded reasoning trajectory.

        Args:
            prompt: The question to answer.
            think_fn: Optional callable(trajectory) -> str that produces thinking text.
                      If None, uses the prompt as the first think step.
            answer_fn: Optional callable(trajectory, answer_prompt) -> str that produces
                       the final answer. If None, returns evidence summary.
            model_id: Model identifier for trajectory metadata.
            provider: Provider name for trajectory metadata.
            task_family: Eval task family label.
            top_k: Number of chunks per retrieval.
            token_budget: Token budget per retrieval (0 = no limit).
        """
        traj = Trajectory(
            prompt=prompt,
            corpus_id=self.corpus_id,
            task_family=task_family,
            model_id=model_id,
            provider=provider,
            strategy_id=self.strategy.strategy_id,
        )

        for plugin in self.plugins:
            plugin.on_start(traj)

        step_count = 0
        while step_count < self.max_steps:
            # Check plugin termination
            for plugin in self.plugins:
                reason = plugin.should_terminate(traj)
                if reason:
                    traj.finalize(traj.final_answer or "(terminated)", reason)
                    self._finish(traj)
                    return traj

            # Fire before_step hooks
            overrides: dict[str, Any] = {}
            for plugin in self.plugins:
                overrides.update(plugin.before_step(traj, step_count))

            # Phase 1: Think
            if think_fn is not None:
                think_text = think_fn(traj)
            else:
                think_text = prompt if step_count == 0 else f"Continue reasoning about: {prompt}"

            think_step = traj.add_step(StepKind.THINK, content=think_text)
            for plugin in self.plugins:
                plugin.after_step(traj, think_step)
            step_count += 1

            # Phase 2: Decide whether to retrieve
            retrieval_query = self.strategy.should_retrieve(traj)
            if retrieval_query:
                response = self._do_retrieval(
                    retrieval_query, top_k=top_k, token_budget=token_budget
                )
                retrieve_step = traj.add_step(
                    StepKind.RETRIEVE,
                    content=retrieval_query,
                    retrieval=RetrievalEvent(
                        query=retrieval_query,
                        corpus_id=self.corpus_id,
                        chunk_ids=response.chunk_ids(),
                        scores=response.scores(),
                        source_paths=[c.source_path for c in response.chunks],
                        token_estimate=response.total_token_estimate,
                    ),
                )
                traj.total_retrieval_tokens += response.total_token_estimate
                for plugin in self.plugins:
                    plugin.after_step(traj, retrieve_step)
                step_count += 1

                # Phase 3: Observe
                observe_text = response.text_block()
                observe_step = traj.add_step(StepKind.OBSERVE, content=observe_text)
                for plugin in self.plugins:
                    plugin.after_step(traj, observe_step)
                step_count += 1

            # Phase 4: Decide whether to answer
            if self.strategy.should_answer(traj) or step_count >= self.max_steps:
                answer_prompt = self.strategy.format_answer_prompt(traj)
                if answer_fn is not None:
                    answer_text = answer_fn(traj, answer_prompt)
                else:
                    answer_text = self._default_answer(traj)

                traj.add_step(StepKind.ANSWER, content=answer_text)
                traj.citations = self._extract_citations(traj)
                traj.finalize(answer_text, reason="completed")
                self._finish(traj)
                return traj

        traj.finalize(traj.final_answer or "(max steps reached)", "max_steps")
        self._finish(traj)
        return traj

    def _do_retrieval(
        self, query: str, *, top_k: int = 5, token_budget: int = 0
    ) -> RetrievalResponse:
        request = RetrievalRequest(
            corpus_id=self.corpus_id,
            query=query,
            top_k=top_k,
            token_budget=token_budget,
        )
        return self.search_tool.search(request)

    def _default_answer(self, traj: Trajectory) -> str:
        chunks_seen = traj.unique_chunk_ids()
        if not chunks_seen:
            return f"I could not find relevant evidence to answer: {traj.prompt}"

        # Collect non-empty lines from evidence, deduplicating
        lines_seen: set[str] = set()
        useful_lines: list[str] = []
        for step in traj.steps:
            if step.kind.value != "observe" or not step.content:
                continue
            for line in step.content.split("\n"):
                line = line.strip()
                if (
                    not line
                    or line.startswith("```")
                    or line.startswith("---")
                    or line.startswith("[")
                    or line in lines_seen
                ):
                    continue
                lines_seen.add(line)
                useful_lines.append(line)

        if not useful_lines:
            return f"Retrieved {len(chunks_seen)} chunks but could not extract relevant content."

        excerpt = "\n".join(useful_lines[:15])
        return f"Here is what was found regarding: {traj.prompt}\n\n{excerpt}"

    def _extract_citations(self, traj: Trajectory) -> list[Citation]:
        citations: list[Citation] = []
        seen: set[str] = set()
        for ev in traj.retrieval_events():
            for i, cid in enumerate(ev.chunk_ids):
                if cid not in seen:
                    seen.add(cid)
                    citations.append(
                        Citation(
                            chunk_id=cid,
                            source_path=ev.source_paths[i] if i < len(ev.source_paths) else "",
                            score=ev.scores[i] if i < len(ev.scores) else 0.0,
                        )
                    )
        return citations

    def _finish(self, traj: Trajectory) -> None:
        for plugin in self.plugins:
            plugin.on_finish(traj)
