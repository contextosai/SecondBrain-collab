"""Tracing — wrap any pattern with OpenTelemetry spans.

Demonstrates:
1. TracedPattern wrapping a ReActAgent
2. trace_pattern() decorator/factory shorthand
3. Chaining tracing with composition (TracedPattern + PatternChain)
4. Custom span attributes
5. Span data inspection with an in-memory exporter

All examples work offline with LocalEchoProvider (no API key needed).

Run with:
    python examples/patterns/10_tracing.py
"""

from __future__ import annotations

from brain.patterns import (
    PatternChain,
    RAGAgent,
    ReActAgent,
    ReflexionAgent,
    TracedPattern,
    trace_pattern,
)
from brain.providers import LocalEchoProvider

provider = LocalEchoProvider()

CORPUS = [
    "SecondBrain is a local-first cognitive runtime.",
    "Patterns: ReAct, PlanExec, Reflexion, MultiAgent, RAG.",
    "All patterns work offline with LocalEchoProvider.",
]


# ---------------------------------------------------------------------------
# 1. TracedPattern — explicit wrapping
# ---------------------------------------------------------------------------


def demo_traced_pattern():
    print("=" * 60)
    print("1. TracedPattern — explicit wrapping")
    print("=" * 60)

    agent = ReActAgent(
        tools={"search": lambda q: f"[{q}]"},
        provider=provider,
        max_steps=4,
    )
    traced = TracedPattern(
        pattern=agent,
        name="demo.react",
        attributes={"environment": "dev", "version": "1.0"},
        record_steps=True,
    )
    result = traced.run("Explain retrieval-augmented generation")
    print(f"  ok={result.ok}  iterations={result.iterations}")
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 2. trace_pattern() factory / decorator
# ---------------------------------------------------------------------------


def demo_trace_pattern_factory():
    print("=" * 60)
    print("2. trace_pattern() factory")
    print("=" * 60)

    # Factory usage
    agent = trace_pattern(
        ReActAgent(
            tools={"search": lambda q: f"[{q}]"},
            provider=provider,
            max_steps=3,
        ),
        name="factory.react",
    )
    result = agent.run("What is the ReAct pattern?")
    print(f"  ok={result.ok}  iterations={result.iterations}")
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 3. Traced chain — trace each stage independently
# ---------------------------------------------------------------------------


def demo_traced_chain():
    print("=" * 60)
    print("3. Traced chain: RAG → Reflexion (each stage traced)")
    print("=" * 60)

    def retriever(q: str, k: int = 3) -> list[str]:
        words = set(q.lower().split())
        matches = [c for c in CORPUS if any(w in c.lower() for w in words)]
        return (matches or CORPUS)[:k]

    chain = PatternChain(
        [
            TracedPattern(
                RAGAgent(retriever=retriever, provider=provider, top_k=3),
                name="chain.rag",
            ),
            TracedPattern(
                ReflexionAgent(provider=provider, max_iterations=1),
                name="chain.reflexion",
            ),
        ]
    )

    result = chain.run("What patterns does SecondBrain support?")
    print(f"  ok={result.ok}  chain_length={result.metadata.get('chain_length')}")
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 4. Attributes forwarded to result metadata
# ---------------------------------------------------------------------------


def demo_metadata_attributes():
    print("=" * 60)
    print("4. Custom attributes in result metadata")
    print("=" * 60)

    agent = TracedPattern(
        ReActAgent(tools={}, provider=provider, max_steps=2),
        name="attr.demo",
        attributes={"team": "platform", "feature": "search-v2"},
        record_steps=True,
    )
    result = agent.run("What is RAG?")
    print(f"  ok={result.ok}")
    # TracedPattern adds span info into result.metadata
    meta = result.metadata
    if "trace_name" in meta:
        print(f"  trace_name={meta['trace_name']}")
    if "latency_ms" in meta:
        print(f"  latency_ms={meta['latency_ms']:.1f}")
    print(f"  metadata keys: {sorted(meta.keys())}")
    print()


if __name__ == "__main__":
    demo_traced_pattern()
    demo_trace_pattern_factory()
    demo_traced_chain()
    demo_metadata_attributes()
    print("[ok] Tracing demo complete.")
    print("Tip: set OTEL_EXPORTER_OTLP_ENDPOINT to ship spans to Jaeger/Tempo.")
