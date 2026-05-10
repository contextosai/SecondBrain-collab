"""Pattern composition — PatternChain and PatternRouter.

Demonstrates:
1. PatternChain: RAGAgent → ReflexionAgent (retrieve then self-improve)
2. PatternRouter: dispatch based on query type
3. TracedPattern: wrap any pattern with OTEL spans

All examples work offline with LocalEchoProvider (no API key needed).
"""

from __future__ import annotations

from brain.providers import LocalEchoProvider


def _get_provider():
    return LocalEchoProvider()


# ---------------------------------------------------------------------------
# 1. PatternChain: RAG → Reflexion
# ---------------------------------------------------------------------------


def demo_chain():
    print("=" * 60)
    print("DEMO 1: PatternChain (RAG → Reflexion)")
    print("=" * 60)

    from brain.patterns import PatternChain, RAGAgent, ReflexionAgent

    # Simple in-memory corpus
    corpus = [
        "SecondBrain uses a 6-layer Context Pyramid for retrieval.",
        "The Kernel provides RunContext, RunBudget, and ToolExecutor.",
        "Patterns include ReAct, Reflexion, RAG, MultiAgent, and HITL.",
        "All patterns work offline with LocalEchoProvider.",
    ]

    def retriever(_query: str, k: int = 3) -> list[str]:
        return corpus[:k]

    provider = _get_provider()
    chain = PatternChain(
        [
            RAGAgent(retriever=retriever, top_k=3, provider=provider),
            ReflexionAgent(max_iterations=1, early_stop=True, provider=provider),
        ]
    )

    result = chain.run("What patterns does SecondBrain support?")
    print(f"\nFinal answer:\n{result.answer}")
    print(f"\nChain steps: {result.metadata['chain_length']}")
    for step in result.metadata["chain_steps"]:
        print(f"  [{step['pattern']}] ok={step['ok']} iterations={step['iterations']}")
    print(f"\nok={result.ok}  total_iterations={result.iterations}")


# ---------------------------------------------------------------------------
# 2. PatternRouter: route by query type
# ---------------------------------------------------------------------------


def demo_router():
    print("\n" + "=" * 60)
    print("DEMO 2: PatternRouter (SQL vs Research routing)")
    print("=" * 60)

    from brain.patterns import PatternRouter, RAGAgent, ReActAgent

    provider = _get_provider()

    db_corpus = [
        "Events table has columns: id, event_type, actor, created_at.",
        "Workflow runs are stored in the workflow_runs table.",
        "SELECT COUNT(*) FROM events WHERE event_type='ingest'",
    ]
    knowledge_base = [
        "SecondBrain is a local-first cognitive runtime.",
        "It supports Anthropic, OpenAI, Gemini, and Ollama providers.",
        "The Antahkarana stack implements a 12-layer cognitive architecture.",
    ]

    def route_fn(task: str) -> str:
        keywords = ("SELECT", "query", "table", "count", "rows", "SQL")
        return "sql" if any(k.lower() in task.lower() for k in keywords) else "research"

    router = PatternRouter(
        routes={
            "sql": RAGAgent(retriever=lambda q, k=3: db_corpus[:k], provider=provider),
            "research": ReActAgent(
                tools={
                    "search": lambda q: next(
                        (c for c in knowledge_base if q.lower()[:6] in c.lower()), knowledge_base[0]
                    )
                },
                provider=provider,
                max_steps=3,
            ),
        },
        route_fn=route_fn,
        default="research",
    )

    for query in [
        "Query the events table for today's ingests",
        "What providers does SecondBrain support?",
    ]:
        result = router.run(query)
        print(f"\nQuery: {query!r}")
        print(f"Route: {result.metadata['route']}  Pattern: {result.metadata['pattern']}")
        print(f"Answer: {result.answer[:120]}")


# ---------------------------------------------------------------------------
# 3. TracedPattern
# ---------------------------------------------------------------------------


def demo_tracing():
    print("\n" + "=" * 60)
    print("DEMO 3: TracedPattern (OTEL span wrapping)")
    print("=" * 60)

    from brain.patterns import ReflexionAgent
    from brain.patterns.tracing import TracedPattern

    provider = _get_provider()
    agent = TracedPattern(
        ReflexionAgent(max_iterations=1, provider=provider),
        name="demo_reflexion",
        attributes={"env": "demo", "version": "0.3.0"},
    )

    result = agent.run("Name two benefits of local-first AI systems.")
    print(f"\nAnswer: {result.answer[:200]}")
    print(f"ok={result.ok}  iterations={result.iterations}")
    if "trace_id" in result.metadata:
        print(f"Trace ID: {result.metadata['trace_id']}")
    else:
        print("(Trace ID: OTEL not configured — install phoenix or another OTLP backend)")


if __name__ == "__main__":
    demo_chain()
    demo_router()
    demo_tracing()
    print("\n[ok] Composition demo complete.")
