"""Async patterns — FastAPI integration example.

Demonstrates:
1. AsyncReActAgent in a FastAPI endpoint (non-blocking)
2. run_concurrent() for parallel agent calls in one request
3. Async retriever with AsyncRAGAgent

Run with:
    pip install fastapi uvicorn
    python examples/patterns/07_async_fastapi.py

Then:
    curl "http://localhost:8000/ask?q=What+is+RAG"
    curl "http://localhost:8000/compare?q=What+is+RAG"
    curl "http://localhost:8000/rag?q=What+patterns+exist"
"""

from __future__ import annotations

import asyncio

from brain.patterns import AsyncRAGAgent, AsyncReActAgent, run_concurrent

# All examples work offline without any API key.
from brain.providers import LocalEchoProvider

provider = LocalEchoProvider()

# ---------------------------------------------------------------------------
# Async agents (module-level singletons — safe to share across requests)
# ---------------------------------------------------------------------------

react_agent = AsyncReActAgent(
    tools={"search": lambda q: f"[search result: {q}]"},
    provider=provider,
    max_steps=4,
)

CORPUS = [
    "SecondBrain is a local-first cognitive runtime.",
    "Patterns: ReAct, PlanExec, Reflexion, MultiAgent, RAG, Stream, HITL, Chain, Router.",
    "All patterns work offline with LocalEchoProvider — no API key needed.",
    "AsyncReActAgent, AsyncRAGAgent, run_concurrent enable FastAPI integration.",
]
rag_agent = AsyncRAGAgent(
    retriever=lambda q, k=3: CORPUS[:k],
    provider=provider,
    top_k=3,
    include_sources=True,
)

# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

try:
    import uvicorn
    from fastapi import FastAPI

    app = FastAPI(title="SecondBrain Async Patterns Demo")

    @app.get("/ask")
    async def ask(q: str = "What is SecondBrain?"):
        """Run a single ReAct agent asynchronously."""
        result = await react_agent.run(q)
        return {
            "answer": result.answer,
            "ok": result.ok,
            "iterations": result.iterations,
        }

    @app.get("/compare")
    async def compare(q: str = "Explain RAG"):
        """Run ReAct and RAG concurrently and return both answers."""
        results = await run_concurrent(
            [
                (react_agent, q),
                (rag_agent, q),
            ]
        )
        return {
            "react": {"answer": results[0].answer, "ok": results[0].ok},
            "rag": {
                "answer": results[1].answer,
                "ok": results[1].ok,
                "sources_count": len(results[1].metadata.get("sources", [])),
            },
        }

    @app.get("/rag")
    async def rag(q: str = "What patterns exist?"):
        """Retrieve grounded context and generate an answer."""
        result = await rag_agent.run(q)
        return {
            "answer": result.answer,
            "chunks_retrieved": result.metadata["chunks_retrieved"],
            "sources": result.metadata.get("sources", []),
        }

    @app.get("/concurrent")
    async def concurrent_demo(n: int = 4):
        """Demonstrate true concurrency: N agents in parallel."""
        import time

        from brain.patterns import AsyncReflexionAgent

        pairs = [
            (
                AsyncReflexionAgent(provider=provider, max_iterations=1),
                f"Question {i}: what is pattern {i}?",
            )
            for i in range(n)
        ]
        t0 = time.perf_counter()
        results = await run_concurrent(pairs)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "n_agents": n,
            "elapsed_ms": elapsed_ms,
            "all_ok": all(r.ok for r in results),
            "answers": [r.answer[:80] for r in results],
        }

    if __name__ == "__main__":
        print("Starting SecondBrain async patterns demo on http://localhost:8000")
        print("Endpoints: /ask  /compare  /rag  /concurrent")
        uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")

except ImportError:
    # FastAPI/uvicorn not installed — show the async patterns directly
    async def _demo():
        print("FastAPI not installed. Running async patterns directly.\n")

        print("1. Single AsyncReActAgent:")
        result = await react_agent.run("What is SecondBrain?")
        print(f"   {result.answer[:100]}\n")

        print("2. run_concurrent (3 agents in parallel):")
        results = await run_concurrent(
            [
                (react_agent, "What is RAG?"),
                (rag_agent, "What patterns exist?"),
                (AsyncReActAgent(provider=provider), "Explain async patterns"),
            ]
        )
        for i, r in enumerate(results):
            print(f"   [{i}] ok={r.ok} | {r.answer[:80]}")

        print("\n[ok] Async demo complete.")
        print("Install fastapi+uvicorn to run the full API: pip install fastapi uvicorn")

    if __name__ == "__main__":
        asyncio.run(_demo())
