#!/usr/bin/env python
"""Example 05 — RAGAgent: Retrieval-Augmented Generation.

Demonstrates:
- Using a simple in-memory retriever (easy to swap for VectorStore)
- Grounded answer generation with cited sources
- Handling the no-context case gracefully

Run:
    python examples/patterns/05_rag_agent.py

No API key needed — uses LocalEchoProvider by default.

To plug in SecondBrain's real VectorStore:
    from brain.retrieve.vector_store import VectorStore
    vs = VectorStore.load("brain/state/vectors")
    retriever = lambda q, k=5: [c.text for c in vs.search(q, top_k=k)]
    agent = RAGAgent(retriever=retriever)
"""

from __future__ import annotations


def _make_provider():
    from brain.providers import LocalEchoProvider

    print("[info] Using LocalEchoProvider (offline mode)\n")
    return LocalEchoProvider()


# In-memory document corpus (simulate a real knowledge base)
DOCUMENTS = [
    "SecondBrain is a local-first cognitive runtime for knowledge, memory, and safe AI execution.",
    "The Antahkarana Stack is SecondBrain's 12-layer cognitive architecture inspired by the Vedic inner instrument model.",  # noqa: E501
    "SecondBrain's kernel provides RunContext, ToolExecutor, and MemoryBundle for governed agent execution.",  # noqa: E501
    "The 6-layer Context Pyramid organises knowledge into MEMORY, INSTITUTIONAL, ANNOTATION, CODE, USAGE, and RUNTIME layers.",  # noqa: E501
    "SecondBrain's provider resilience layer supports OpenAI, Anthropic, Gemini, Ollama, and a local echo fallback.",  # noqa: E501
    "ReAct agents interleave Thought and Action steps, executing tools and observing results until reaching a Final Answer.",  # noqa: E501
    "RAG (Retrieval-Augmented Generation) grounds LLM answers in retrieved evidence, reducing hallucination.",  # noqa: E501
    "Plan-and-Execute separates task decomposition from execution, improving performance on multi-step tasks.",  # noqa: E501
    "Reflexion agents self-critique their answers and iteratively improve them through structured reflection.",  # noqa: E501
    "MultiAgentOrchestrator runs N sub-agents in parallel and synthesizes their outputs via an LLM.",  # noqa: E501
]


def keyword_retriever(query: str, top_k: int = 3) -> list[str]:
    """Simple keyword-overlap retriever. Replace with VectorStore for production."""
    query_words = set(query.lower().split())
    scored = []
    for doc in DOCUMENTS:
        doc_words = set(doc.lower().split())
        score = len(query_words & doc_words)
        scored.append((score, doc))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [doc for _, doc in scored[:top_k] if _ > 0]


def main():
    from brain.patterns import RAGAgent

    provider = _make_provider()
    agent = RAGAgent(retriever=keyword_retriever, provider=provider, top_k=3)

    questions = [
        "What is the Antahkarana Stack?",
        "How does SecondBrain handle provider failures?",
        "What patterns does SecondBrain support for agentic AI?",
        "What is quantum computing?",  # Out-of-corpus → graceful fallback
    ]

    print("=" * 60)
    print("RAGAgent Demo")
    print("=" * 60)

    for q in questions:
        print(f"\nQ: {q}")
        result = agent.run(q)
        print(f"A: {result.answer[:200]}")
        sources = result.metadata.get("sources", [])
        print(f"   [{len(sources)} source(s) retrieved]")
        for i, src in enumerate(sources, 1):
            print(f"   [{i}] {src[:80]}...")


if __name__ == "__main__":
    main()
