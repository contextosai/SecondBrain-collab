"""Benchmark runner for brain.patterns.

Measures latency, step count, and token usage for each pattern using
LocalEchoProvider (offline, deterministic, zero cost).

Run:
    python brain/patterns/bench.py
    python brain/patterns/bench.py --json > docs/bench_results.json

With a real provider (set ANTHROPIC_API_KEY):
    python brain/patterns/bench.py --provider anthropic --runs 3
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class BenchResult:
    pattern: str
    runs: int
    latency_ms_mean: float
    latency_ms_p50: float
    latency_ms_p95: float
    iterations_mean: float
    ok_rate: float
    provider: str
    samples: list[dict] = field(default_factory=list)


def _make_provider(name: str) -> Any:
    if name == "local":
        from brain.providers import LocalEchoProvider

        return LocalEchoProvider()
    if name == "anthropic":
        from brain.providers.anthropic_messages import AnthropicMessagesProvider

        return AnthropicMessagesProvider()
    if name == "openai":
        from brain.providers.openai_responses import OpenAIResponsesProvider

        return OpenAIResponsesProvider()
    raise ValueError(f"Unknown provider: {name}")


def bench_react(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import ReActAgent

    def noop(q: str) -> str:
        return f"result for: {q}"

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        agent = ReActAgent(tools={"search": noop}, provider=provider, max_steps=4)
        t0 = time.perf_counter()
        r = agent.run("What is the capital of France?")
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.iterations)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="ReActAgent",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_plan_execute(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import PlanAndExecuteAgent

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        agent = PlanAndExecuteAgent(provider=provider, max_plan_steps=3)
        t0 = time.perf_counter()
        r = agent.run("Research and summarise the history of the printing press")
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.iterations)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="PlanAndExecuteAgent",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_reflexion(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import ReflexionAgent

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        agent = ReflexionAgent(provider=provider, max_iterations=2)
        t0 = time.perf_counter()
        r = agent.run("Explain RAG in one paragraph")
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.iterations)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="ReflexionAgent",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_multi_agent(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import MultiAgentOrchestrator, ReActAgent, SubTask

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        subtasks = [
            SubTask("a", "Explain neural networks", ReActAgent(provider=provider, max_steps=2)),
            SubTask("b", "Explain backpropagation", ReActAgent(provider=provider, max_steps=2)),
            SubTask("c", "Explain gradient descent", ReActAgent(provider=provider, max_steps=2)),
        ]
        orch = MultiAgentOrchestrator(provider=provider, timeout_s=10.0)
        t0 = time.perf_counter()
        r = orch.run("Explain the fundamentals of deep learning", subtasks=subtasks)
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.iterations)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="MultiAgentOrchestrator",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_rag(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import RAGAgent

    DOCS = [
        "SecondBrain is a local-first cognitive runtime for knowledge and safe AI execution.",
        "The Antahkarana Stack provides 12 layers of cognitive architecture.",
        "RAG combines retrieval with generation for grounded answers.",
        "ReAct agents interleave reasoning and tool use in alternating steps.",
    ]

    def retriever(q: str, k: int = 3) -> list[str]:
        words = set(q.lower().split())
        scored = sorted(DOCS, key=lambda d: sum(w in d.lower() for w in words), reverse=True)
        return scored[:k]

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        agent = RAGAgent(retriever=retriever, provider=provider, top_k=3)
        t0 = time.perf_counter()
        r = agent.run("What is SecondBrain and how does it use RAG?")
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.iterations)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="RAGAgent",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_streaming(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import EventKind, StreamingReActAgent

    def noop(q: str) -> str:
        return f"result: {q}"

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        agent = StreamingReActAgent(tools={"search": noop}, provider=provider, max_steps=4)
        t0 = time.perf_counter()
        events = list(agent.stream("Summarise the history of the internet"))
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        final = next((e for e in reversed(events) if e.kind == EventKind.FINAL), None)
        iters.append(len([e for e in events if e.kind == EventKind.THOUGHT]))
        ok_count += 1 if final is not None else 0

    latencies.sort()
    return BenchResult(
        pattern="StreamingReActAgent",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_hitl(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import HITLAgent, allow_all

    def noop(q: str) -> str:
        return f"result: {q}"

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        agent = HITLAgent(
            tools={"search": noop},
            provider=provider,
            max_steps=4,
            review_fn=allow_all,
        )
        t0 = time.perf_counter()
        r = agent.run("Research best practices for API design")
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.approved_steps)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="HITLAgent",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_chain(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import PatternChain, RAGAgent, ReflexionAgent

    DOCS = [
        "SecondBrain is a local-first cognitive runtime.",
        "Patterns: ReAct, Reflexion, RAG, PlanExec, MultiAgent.",
        "All patterns work offline with LocalEchoProvider.",
    ]

    def retriever(q: str, k: int = 3) -> list[str]:
        return DOCS[:k]

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        chain = PatternChain(
            [
                RAGAgent(retriever=retriever, provider=provider, top_k=3),
                ReflexionAgent(provider=provider, max_iterations=1),
            ]
        )
        t0 = time.perf_counter()
        r = chain.run("What patterns does SecondBrain support?")
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.iterations)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="PatternChain",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_router(provider: Any, runs: int) -> BenchResult:
    from brain.patterns import PatternRouter, RAGAgent, ReActAgent

    DOCS = ["The system has 1,234 events.", "Uptime is 99.9%."]

    ROUTES = {
        "data": RAGAgent(retriever=lambda q, k=3: DOCS[:k], provider=provider),
        "research": ReActAgent(
            tools={"search": lambda q: f"[{q}]"},
            provider=provider,
            max_steps=3,
        ),
    }

    def route_fn(task: str) -> str:
        keywords = ("how many", "count", "list")
        return "data" if any(k in task.lower() for k in keywords) else "research"

    TASKS = [
        "How many events last week?",
        "Explain vector embeddings",
        "Latest AI safety research",
    ]

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):
        router = PatternRouter(routes=ROUTES, route_fn=route_fn, default="research")
        task = TASKS[_ % len(TASKS)]
        t0 = time.perf_counter()
        r = router.run(task)
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(r.iterations)
        if r.ok:
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="PatternRouter",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


def bench_async(provider: Any, runs: int) -> BenchResult:
    import asyncio

    from brain.patterns import AsyncReActAgent, run_concurrent

    latencies = []
    iters = []
    ok_count = 0

    for _ in range(runs):

        async def _run() -> list[Any]:
            _noop = {"search": lambda q: f"[{q}]"}

            def _a() -> AsyncReActAgent:
                return AsyncReActAgent(tools=_noop, provider=provider, max_steps=3)

            agents_tasks = [
                (_a(), "What is RAG?"),
                (_a(), "What is ReAct?"),
                (_a(), "What is Reflexion?"),
            ]
            return await run_concurrent(agents_tasks)

        t0 = time.perf_counter()
        results = asyncio.run(_run())
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed)
        iters.append(sum(r.iterations for r in results) / len(results))
        if all(r.ok for r in results):
            ok_count += 1

    latencies.sort()
    return BenchResult(
        pattern="AsyncReActAgent (×3 concurrent)",
        runs=runs,
        latency_ms_mean=round(statistics.mean(latencies), 2),
        latency_ms_p50=round(latencies[len(latencies) // 2], 2),
        latency_ms_p95=round(latencies[int(len(latencies) * 0.95)], 2),
        iterations_mean=round(statistics.mean(iters), 2),
        ok_rate=round(ok_count / runs, 3),
        provider=provider.__class__.__name__,
    )


BENCHMARKS = [
    bench_react,
    bench_plan_execute,
    bench_reflexion,
    bench_multi_agent,
    bench_rag,
    bench_streaming,
    bench_hitl,
    bench_chain,
    bench_router,
    bench_async,
]


def run_all(provider_name: str = "local", runs: int = 5) -> list[BenchResult]:
    provider = _make_provider(provider_name)
    results = []
    for bench_fn in BENCHMARKS:
        print(f"  Benchmarking {bench_fn.__name__.replace('bench_', '')} ...", file=sys.stderr)
        result = bench_fn(provider, runs)
        results.append(result)
        print(
            f"    {result.pattern}: {result.latency_ms_mean:.1f}ms mean, "
            f"{result.iterations_mean:.1f} steps, ok={result.ok_rate:.0%}",
            file=sys.stderr,
        )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Benchmark brain.patterns")
    parser.add_argument("--provider", default="local", choices=["local", "anthropic", "openai"])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--json", action="store_true", dest="json_out")
    args = parser.parse_args()

    print(f"Running {args.runs} run(s) per pattern with provider={args.provider}", file=sys.stderr)
    results = run_all(args.provider, args.runs)

    if args.json_out:
        print(json.dumps([asdict(r) for r in results], indent=2))
    else:
        cols = f"{'Mean ms':>10} {'P50 ms':>8} {'P95 ms':>8} {'Steps':>7} {'OK':>6}"
        print(f"\n{'Pattern':<28} {cols}")
        print("-" * 72)
        for r in results:
            print(
                f"{r.pattern:<28} {r.latency_ms_mean:>10.1f} {r.latency_ms_p50:>8.1f} "
                f"{r.latency_ms_p95:>8.1f} {r.iterations_mean:>7.1f} {r.ok_rate:>6.0%}"
            )
        print(f"\nProvider: {results[0].provider}   Runs: {args.runs}")
