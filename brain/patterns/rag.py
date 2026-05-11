"""RAGAgent — Retrieval-Augmented Generation.

Pattern:
  1. Retrieve: fetch the top-k relevant chunks for the query.
  2. Augment: prepend retrieved context to the generation prompt.
  3. Generate: produce an answer grounded in the retrieved evidence.
  4. Cite: surface which chunks were used.

The retriever is any callable: (query: str, top_k: int) -> list[str].
Plug in SecondBrain's VectorStore, a BM25 index, or a simple keyword search.

Reference: Lewis et al., 2020 — "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks"

Usage::

    from brain.patterns.rag import RAGAgent

    docs = [
        "Paris is the capital of France and home to the Eiffel Tower.",
        "Berlin is the capital of Germany.",
        "Madrid is the capital of Spain.",
    ]

    def simple_retriever(query: str, top_k: int = 3) -> list[str]:
        # Real use: embed query + cosine search. Here: keyword overlap.
        scored = sorted(docs, key=lambda d: sum(w in d.lower() for w in query.lower().split()), reverse=True)
        return scored[:top_k]

    agent = RAGAgent(retriever=simple_retriever)
    result = agent.run("What is the capital of France?")
    print(result.answer)
    print("Sources used:", result.metadata.get("sources"))

    # SecondBrain VectorStore integration:
    # from brain.retrieve.vector_store import VectorStore
    # vs = VectorStore.load("brain/state/vectors")
    # agent = RAGAgent(retriever=lambda q, k=5: [c.text for c in vs.search(q, top_k=k)])
"""  # noqa: E501

from __future__ import annotations

import logging
from typing import Any, Callable

from brain.providers.base import LLMProvider

from .base import BasePattern, PatternResult, Step

logger = logging.getLogger(__name__)

Retriever = Callable[[str, int], list[str]]

_SYSTEM_PROMPT = """\
You are a grounded question-answering agent. Answer the question using ONLY the provided context.
If the context does not contain enough information to answer, say "I don't know based on the provided context."
Always be concise. When you quote or paraphrase the context, indicate which passage supports it.
"""  # noqa: E501

_NO_CONTEXT_SYSTEM = """\
You are a helpful assistant. The retrieval step returned no relevant documents.
Answer as best you can from general knowledge, but clearly note that no retrieved context was available.
"""  # noqa: E501


def _format_context(chunks: list[str]) -> str:
    return "\n\n".join(f"[{i + 1}] {chunk}" for i, chunk in enumerate(chunks))


class RAGAgent(BasePattern):
    """Retrieval-Augmented Generation agent.

    Args:
        retriever: callable(query, top_k) -> list[str] of text chunks.
            Defaults to a no-op that returns an empty list (offline-safe).
        provider: LLMProvider instance; defaults to LocalEchoProvider.
        top_k: number of chunks to retrieve.
        include_sources: attach retrieved chunks to result metadata.
    """

    def __init__(
        self,
        retriever: Retriever | None = None,
        provider: LLMProvider | None = None,
        top_k: int = 5,
        include_sources: bool = True,
    ) -> None:
        self.retriever: Retriever = retriever or (lambda q, k: [])
        self.top_k = top_k
        self.include_sources = include_sources
        self._provider = provider

    def _get_provider(self) -> LLMProvider:
        if self._provider is not None:
            return self._provider
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()

    def run(self, task: str, **kwargs: Any) -> PatternResult:
        provider = self._get_provider()
        steps: list[Step] = []

        # Step 1: Retrieve
        chunks: list[str] = []
        try:
            chunks = self.retriever(task, self.top_k)
            if not isinstance(chunks, list):
                chunks = list(chunks)
        except Exception as exc:  # noqa: BLE001
            logger.warning("RAGAgent: retriever failed: %s", exc)

        retrieval_step = Step(
            index=0,
            action="retrieve",
            action_input=task,
            observation=f"{len(chunks)} chunk(s) retrieved",
        )
        steps.append(retrieval_step)

        # Step 2: Augment + Generate
        if chunks:
            context_text = _format_context(chunks)
            system = _SYSTEM_PROMPT
            user_content = f"Context:\n{context_text}\n\nQuestion: {task}"
        else:
            system = _NO_CONTEXT_SYSTEM
            user_content = task

        try:
            result = provider.generate(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_content},
                ],
                tools=[],
                tool_choice="none",
            )
            answer = result.text.strip()
        except Exception as exc:  # noqa: BLE001
            return PatternResult(
                answer="",
                steps=steps,
                iterations=1,
                ok=False,
                error=str(exc),
            )

        generate_step = Step(
            index=1,
            action="generate",
            action_input=user_content[:200],
            observation=answer[:200],
        )
        steps.append(generate_step)

        metadata: dict[str, Any] = {}
        if self.include_sources:
            metadata["sources"] = chunks
            metadata["chunks_retrieved"] = len(chunks)

        return PatternResult(
            answer=answer,
            steps=steps,
            iterations=2,
            metadata=metadata,
        )
