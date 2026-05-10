"""Answer aggregation for parallel thinking."""

from __future__ import annotations

import logging
from typing import Any

from brain.eval import generate_with_prompt
from brain.grounded.harness.trajectory import (
    Citation,
    StepKind,
    Trajectory,
)
from brain.prompts import PromptStore

logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


def aggregate_answers(
    question: str,
    trajectories: list[Trajectory],
    *,
    agent: Any | None = None,
) -> Trajectory:
    """Aggregate multiple rollout answers into a single trajectory.

    If an agent with an LLM provider is given, uses it for synthesis.
    Otherwise, selects the best answer by evidence count.
    """
    merged = Trajectory(
        prompt=question,
        corpus_id=trajectories[0].corpus_id if trajectories else "default",
        task_family=trajectories[0].task_family if trajectories else "",
        strategy_id="parallel_aggregate",
    )

    # Merge all unique citations
    all_citations: dict[str, Citation] = {}
    for traj in trajectories:
        for cit in traj.citations:
            if cit.chunk_id not in all_citations or cit.score > all_citations[cit.chunk_id].score:
                all_citations[cit.chunk_id] = cit

    merged.citations = list(all_citations.values())

    # Collect candidate answers
    candidates = [t.final_answer for t in trajectories if t.final_answer]

    # Sum token counts
    merged.total_input_tokens = sum(t.total_input_tokens for t in trajectories)
    merged.total_output_tokens = sum(t.total_output_tokens for t in trajectories)
    merged.total_retrieval_tokens = sum(t.total_retrieval_tokens for t in trajectories)

    if agent is not None and hasattr(agent, "_get_provider"):
        provider = agent._get_provider()
        if provider is not None:
            answer = _llm_aggregate(question, candidates, all_citations, provider, merged, agent)
            merged.add_step(StepKind.AGGREGATE, content=answer)
            merged.finalize(answer, "parallel_aggregated")
            return merged

    # Deterministic: pick answer with most citations
    best = max(trajectories, key=lambda t: len(t.citations))
    merged.add_step(StepKind.AGGREGATE, content=best.final_answer)
    merged.finalize(best.final_answer, "parallel_best_of_n")
    return merged


def _llm_aggregate(
    question: str,
    candidates: list[str],
    citations: dict[str, Citation],
    provider: Any,
    trajectory: Trajectory,
    agent: Any | None,
) -> str:
    candidates_text = "\n\n---\n\n".join(
        f"Candidate {i + 1}:\n{c}" for i, c in enumerate(candidates)
    )
    citation_ids = ", ".join(sorted(citations.keys()))

    messages = [
        {
            "question": question,
            "citation_ids": citation_ids,
            "candidates_text": candidates_text,
        },
    ]

    try:
        runtime = generate_with_prompt(
            provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="grounded.parallel_aggregate",
            variables=messages[0],
            tools=[],
            timeout_s=60,
            request_text=question,
            context_text=f"{citation_ids}\n\n{candidates_text}",
            callsite="grounded.parallel_aggregate",
            session_id=trajectory.trajectory_id,
            trace_id=trajectory.trajectory_id,
            event_log=getattr(agent, "event_log", None),
        )
        trajectory.total_input_tokens += runtime.result.input_tokens
        trajectory.total_output_tokens += runtime.result.output_tokens
        return runtime.result.text
    except Exception:
        logger.warning("LLM aggregation failed, using best-of-N", exc_info=True)
        return candidates[0] if candidates else ""
