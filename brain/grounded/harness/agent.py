"""Grounded reasoning agent — wraps environment with LLM integration."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from brain.eval import generate_with_prompt
from brain.grounded.harness.environment import GroundedEnvironment
from brain.grounded.harness.lifecycle import LifecycleHook
from brain.grounded.harness.strategy import DefaultStrategy, GroundedStrategy
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.tools.vector_search import GroundedVectorSearch
from brain.prompts import PromptStore

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


class GroundedAgent:
    """High-level grounded reasoning agent.

    Integrates an LLM provider with the grounded environment for
    think/retrieve/answer loops.
    """

    def __init__(
        self,
        *,
        provider_name: str | None = None,
        model: str | None = None,
        strategy: GroundedStrategy | None = None,
        plugins: list[LifecycleHook] | None = None,
        max_steps: int = 10,
        corpus_id: str = "default",
        persist_dir: Path | None = None,
        top_k: int = 5,
        token_budget: int = 0,
        event_log: Any | None = None,
    ):
        self.provider_name = provider_name
        self.model = model
        self.strategy = strategy or DefaultStrategy()
        self.plugins = plugins or []
        self.max_steps = max_steps
        self.corpus_id = corpus_id
        self.persist_dir = persist_dir
        self.top_k = top_k
        self.token_budget = token_budget
        self.event_log = event_log
        self._provider: Any = None
        self._provider_resolved = False

    def _get_provider(self) -> Any:
        if self._provider_resolved:
            return self._provider

        self._provider_resolved = True
        if self.provider_name is None:
            return None

        try:
            from brain.providers import make_provider

            self._provider = make_provider(self.provider_name, self.model)
        except Exception as exc:
            logger.warning(
                "Failed to init provider %s: %s — using deterministic mode", self.provider_name, exc
            )
            self._provider = None

        return self._provider

    def _llm_think(self, trajectory: Trajectory) -> str:
        provider = self._get_provider()
        if provider is None:
            return trajectory.prompt if not trajectory.steps else f"Analyzing: {trajectory.prompt}"
        evidence_text = "\n\n".join(
            step.content[:2000]
            for step in trajectory.steps
            if step.kind.value == "observe" and step.content
        )

        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="grounded.think",
                variables={
                    "question": trajectory.prompt,
                    "evidence_text": evidence_text or "(none)",
                },
                tools=[],
                timeout_s=30,
                request_text=trajectory.prompt,
                context_text=evidence_text,
                callsite="grounded.agent.think",
                session_id=trajectory.trajectory_id,
                trace_id=trajectory.trajectory_id,
                event_log=self.event_log,
            )
            trajectory.total_input_tokens += runtime.result.input_tokens
            trajectory.total_output_tokens += runtime.result.output_tokens
            return runtime.result.text
        except Exception as exc:
            logger.warning("LLM think failed: %s — using deterministic", exc)
            return trajectory.prompt

    def _llm_answer(self, trajectory: Trajectory, answer_prompt: str) -> str:
        provider = self._get_provider()
        if provider is None:
            return self._deterministic_answer(trajectory)

        evidence_text = ""
        for step in trajectory.steps:
            if step.kind.value == "observe" and step.content:
                evidence_text += step.content + "\n\n"

        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="grounded.answer",
                variables={
                    "evidence_text": evidence_text[:8000] or "(none)",
                    "answer_prompt": answer_prompt,
                },
                tools=[],
                timeout_s=60,
                request_text=trajectory.prompt,
                context_text=evidence_text,
                callsite="grounded.agent.answer",
                session_id=trajectory.trajectory_id,
                trace_id=trajectory.trajectory_id,
                event_log=self.event_log,
            )
            trajectory.total_input_tokens += runtime.result.input_tokens
            trajectory.total_output_tokens += runtime.result.output_tokens
            return runtime.result.text
        except Exception as exc:
            logger.warning("LLM answer failed: %s — using deterministic", exc)
            return self._deterministic_answer(trajectory)

    def _deterministic_answer(self, trajectory: Trajectory) -> str:
        """Synthesize an extractive answer from retrieved evidence without an LLM."""
        chunks = trajectory.unique_chunk_ids()
        if not chunks:
            return f"No evidence found for: {trajectory.prompt}"

        # Collect evidence from OBSERVE steps, grouped by source
        source_extracts: dict[str, list[str]] = {}
        for step in trajectory.steps:
            if step.kind.value != "observe" or not step.content:
                continue
            # Parse the text_block format: [chunk_id] [source_path]\ncontent
            for block in step.content.split("\n\n---\n\n"):
                block = block.strip()
                if not block:
                    continue
                # Extract source from header line
                lines = block.split("\n", 1)
                header = lines[0]
                body = lines[1].strip() if len(lines) > 1 else ""
                if not body:
                    continue
                # Extract a clean source label from the header
                source_match = re.search(r"\[([^\]]+)\]\s*$", header)
                source = source_match.group(1) if source_match else header
                # Take meaningful sentences from the body (skip code fences, empty lines)
                sentences: list[str] = []
                for line in body.split("\n"):
                    line = line.strip()
                    if not line or line.startswith("```") or line.startswith("---"):
                        continue
                    sentences.append(line)
                if sentences:
                    source_extracts.setdefault(source, []).extend(sentences[:5])

        if not source_extracts:
            return f"Retrieved {len(chunks)} chunks but could not extract relevant content."

        # Build a structured extractive answer
        parts: list[str] = []
        for source, sentences in source_extracts.items():
            # Use just the filename for readability
            short_source = Path(source).name if "/" in source else source
            unique_sentences = list(dict.fromkeys(sentences))  # preserve order, dedup
            excerpt = " ".join(unique_sentences[:4])
            parts.append(f"- {excerpt} (source: {short_source})")

        answer_body = "\n".join(parts)
        return f"Here is what was found regarding: {trajectory.prompt}\n\n{answer_body}"

    def answer(self, question: str, *, task_family: str = "") -> Trajectory:
        """Run a full grounded reasoning trajectory for a question."""
        env = GroundedEnvironment(
            search_tool=GroundedVectorSearch(persist_dir=self.persist_dir),
            strategy=self.strategy,
            plugins=self.plugins,
            max_steps=self.max_steps,
            corpus_id=self.corpus_id,
        )

        return env.run(
            prompt=question,
            think_fn=self._llm_think,
            answer_fn=self._llm_answer,
            model_id=self.model or "",
            provider=self.provider_name or "",
            task_family=task_family,
            top_k=self.top_k,
            token_budget=self.token_budget,
        )
