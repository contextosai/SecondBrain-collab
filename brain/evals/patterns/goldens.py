"""Golden task definitions for brain.patterns eval harness.

Each GoldenTask describes:
- ``id``: unique identifier
- ``pattern``: which pattern to run (react / rag / reflexion / plan / chain)
- ``task``: the natural-language prompt sent to the agent
- ``must_contain``: keywords that MUST appear in the answer (ALL required)
- ``must_not_contain``: keywords that MUST NOT appear in the answer
- ``min_iterations``: minimum number of LLM calls expected
- ``corpus``: optional list of text chunks injected as the retriever corpus
  (used by rag / chain patterns)

These goldens run offline with ``LocalEchoProvider`` — they validate structural
correctness (steps taken, keywords echoed) rather than semantic quality.
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["GoldenTask", "GOLDENS"]


@dataclass
class GoldenTask:
    id: str
    pattern: str
    task: str
    must_contain: list[str] = field(default_factory=list)
    must_not_contain: list[str] = field(default_factory=list)
    min_iterations: int = 1
    corpus: list[str] = field(default_factory=list)


GOLDENS: list[GoldenTask] = [
    # ------------------------------------------------------------------
    # ReAct pattern
    # ------------------------------------------------------------------
    GoldenTask(
        id="react_01",
        pattern="react",
        task="What is the capital of France?",
        must_contain=["france"],
        min_iterations=1,
    ),
    GoldenTask(
        id="react_02",
        pattern="react",
        task="Search for the latest research on transformer architectures",
        must_contain=["transformer"],
        min_iterations=1,
    ),
    GoldenTask(
        id="react_03",
        pattern="react",
        task="Find information about retrieval-augmented generation",
        must_contain=["retrieval"],
        min_iterations=1,
    ),
    # ------------------------------------------------------------------
    # RAG pattern
    # ------------------------------------------------------------------
    GoldenTask(
        id="rag_01",
        pattern="rag",
        task="What authentication method does the API use?",
        corpus=[
            "The API uses OAuth2 for authentication with JWT tokens.",
            "Rate limit: 100 requests per minute per API key.",
            "Webhooks require HMAC-SHA256 signatures for security.",
        ],
        must_contain=["oauth2"],
        min_iterations=1,
    ),
    GoldenTask(
        id="rag_02",
        pattern="rag",
        task="What is the rate limit for the API?",
        corpus=[
            "The API uses OAuth2 for authentication.",
            "Rate limit: 100 requests per minute per API key.",
            "Cache responses locally to avoid hitting limits.",
        ],
        must_contain=["rate"],
        min_iterations=1,
    ),
    GoldenTask(
        id="rag_03",
        pattern="rag",
        task="Explain the SecondBrain architecture",
        corpus=[
            "SecondBrain is a local-first cognitive runtime for knowledge management.",
            "The Antahkarana Stack provides 12 cognitive architecture layers.",
            "All patterns work offline with LocalEchoProvider.",
        ],
        must_contain=["secondbrain"],
        min_iterations=1,
    ),
    # ------------------------------------------------------------------
    # Reflexion pattern
    # ------------------------------------------------------------------
    GoldenTask(
        id="reflexion_01",
        pattern="reflexion",
        task="Explain the trade-offs between RAG and fine-tuning",
        must_contain=["rag", "fine-tuning"],
        min_iterations=1,
    ),
    GoldenTask(
        id="reflexion_02",
        pattern="reflexion",
        task="Review this Python code for edge cases: def avg(nums): return sum(nums)/len(nums)",
        must_contain=["avg", "nums"],
        min_iterations=1,
    ),
    # ------------------------------------------------------------------
    # Plan-and-Execute pattern
    # ------------------------------------------------------------------
    GoldenTask(
        id="plan_01",
        pattern="plan",
        task="Research and summarise the history of machine learning",
        must_contain=["machine learning"],
        min_iterations=1,
    ),
    GoldenTask(
        id="plan_02",
        pattern="plan",
        task=(
            "Analyse this meeting transcript and list action items:\n"
            "Alice: Ship auth by Friday. Bob: I'll own the migration script."
        ),
        must_contain=["alice", "bob"],
        min_iterations=1,
    ),
    # ------------------------------------------------------------------
    # PatternChain (RAG → Reflexion)
    # ------------------------------------------------------------------
    GoldenTask(
        id="chain_01",
        pattern="chain",
        task="What security mechanisms does the API use?",
        corpus=[
            "The API uses OAuth2 for authentication.",
            "Webhooks require HMAC-SHA256 signatures.",
            "All tokens expire after 1 hour.",
        ],
        must_contain=["oauth2"],
        min_iterations=2,  # RAG step + Reflexion step
    ),
    GoldenTask(
        id="chain_02",
        pattern="chain",
        task="Summarise the SecondBrain feature set",
        corpus=[
            "SecondBrain supports ReAct, Reflexion, RAG, and PlanExec patterns.",
            "It runs locally with no API key required.",
            "The vault stores markdown knowledge files.",
        ],
        must_contain=["react"],
        min_iterations=2,
    ),
]
