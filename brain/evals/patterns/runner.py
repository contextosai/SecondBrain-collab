"""Pattern eval runner — runs golden tasks and grades them.

Usage::

    from brain.evals.patterns.runner import PatternEvalRunner

    runner = PatternEvalRunner()
    results = runner.run_all()
    runner.print_report(results)

CLI::

    python -m brain.evals.patterns.runner
    python -m brain.evals.patterns.runner --json
    python -m brain.evals.patterns.runner --id react_01
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from typing import Any

from .goldens import GOLDENS, GoldenTask

__all__ = ["EvalResult", "PatternEvalRunner"]


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------


@dataclass
class EvalResult:
    id: str
    pattern: str
    task: str
    ok: bool
    answer: str
    iterations: int
    missing_keywords: list[str] = field(default_factory=list)
    forbidden_keywords: list[str] = field(default_factory=list)
    error: str = ""


# ---------------------------------------------------------------------------
# Graders
# ---------------------------------------------------------------------------


def _grade(result: Any, golden: GoldenTask) -> EvalResult:
    """Grade a PatternResult / HITLResult against a GoldenTask."""
    answer_lower = (result.answer or "").lower()

    missing = [kw for kw in golden.must_contain if kw.lower() not in answer_lower]
    forbidden = [kw for kw in golden.must_not_contain if kw.lower() in answer_lower]
    iter_ok = result.iterations >= golden.min_iterations

    ok = result.ok and not missing and not forbidden and iter_ok

    return EvalResult(
        id=golden.id,
        pattern=golden.pattern,
        task=golden.task[:80],
        ok=ok,
        answer=result.answer[:200] if result.answer else "",
        iterations=result.iterations,
        missing_keywords=missing,
        forbidden_keywords=forbidden,
        error=result.error or "",
    )


# ---------------------------------------------------------------------------
# Pattern factory
# ---------------------------------------------------------------------------


def _build_pattern(golden: GoldenTask, provider: Any) -> Any:
    """Instantiate the right pattern for the golden task."""
    from brain.patterns import (
        PatternChain,
        PlanAndExecuteAgent,
        RAGAgent,
        ReActAgent,
        ReflexionAgent,
    )

    def retriever(q: str, k: int = 3) -> list[str]:
        if not golden.corpus:
            return []
        q_lower = q.lower()
        words = set(q_lower.split())
        scored = sorted(
            golden.corpus,
            key=lambda c: sum(w in c.lower() for w in words),
            reverse=True,
        )
        return scored[:k]

    p = golden.pattern
    if p == "react":
        return ReActAgent(
            tools={"search": lambda q: f"[search: {q}]"},
            provider=provider,
            max_steps=4,
        )
    if p == "rag":
        return RAGAgent(retriever=retriever, provider=provider, top_k=3)
    if p == "reflexion":
        return ReflexionAgent(provider=provider, max_iterations=2)
    if p == "plan":
        return PlanAndExecuteAgent(provider=provider, max_plan_steps=3)
    if p == "chain":
        return PatternChain(
            [
                RAGAgent(retriever=retriever, provider=provider, top_k=3),
                ReflexionAgent(provider=provider, max_iterations=1),
            ]
        )
    raise ValueError(f"Unknown pattern: {p!r}")


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


class PatternEvalRunner:
    """Runs golden pattern tasks and grades answers.

    Args:
        provider_name: LLM provider to use (default: ``"local"``).
        goldens: List of :class:`GoldenTask` objects (default: all built-ins).
    """

    def __init__(
        self,
        provider_name: str = "local",
        goldens: list[GoldenTask] | None = None,
    ) -> None:
        self.provider_name = provider_name
        self.goldens = goldens if goldens is not None else GOLDENS
        self._provider = self._make_provider(provider_name)

    @staticmethod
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
        raise ValueError(f"Unknown provider: {name!r}")

    def run_one(self, golden: GoldenTask) -> EvalResult:
        """Run a single golden task and return a graded :class:`EvalResult`."""
        try:
            pattern = _build_pattern(golden, self._provider)
            result = pattern.run(golden.task)
            return _grade(result, golden)
        except Exception as exc:  # noqa: BLE001
            return EvalResult(
                id=golden.id,
                pattern=golden.pattern,
                task=golden.task[:80],
                ok=False,
                answer="",
                iterations=0,
                error=str(exc),
            )

    def run_all(self, ids: list[str] | None = None) -> list[EvalResult]:
        """Run all (or a subset of) golden tasks.

        Args:
            ids: Optional list of golden IDs to run. Runs all if ``None``.

        Returns:
            List of :class:`EvalResult` objects in the same order as
            ``self.goldens``.
        """
        targets = self.goldens
        if ids:
            id_set = set(ids)
            targets = [g for g in self.goldens if g.id in id_set]
        return [self.run_one(g) for g in targets]

    def print_report(self, results: list[EvalResult]) -> None:
        """Print a human-readable pass/fail report to stdout."""
        passed = sum(1 for r in results if r.ok)
        total = len(results)
        print(f"\nPattern Evals: {passed}/{total} passed\n")
        print(f"{'ID':<16} {'Pattern':<12} {'OK':>4} {'Iters':>6}  Notes")
        print("-" * 70)
        for r in results:
            status = "PASS" if r.ok else "FAIL"
            notes = ""
            if r.missing_keywords:
                notes += f"missing={r.missing_keywords} "
            if r.forbidden_keywords:
                notes += f"forbidden={r.forbidden_keywords} "
            if r.error:
                notes += f"error={r.error[:40]}"
            print(f"{r.id:<16} {r.pattern:<12} {status:>4} {r.iterations:>6}  {notes}")
        print()


# ---------------------------------------------------------------------------
# __main__
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run pattern golden evals")
    parser.add_argument("--provider", default="local", choices=["local", "anthropic", "openai"])
    parser.add_argument("--id", dest="ids", nargs="*", help="Run specific golden IDs only")
    parser.add_argument("--json", action="store_true", dest="json_out")
    args = parser.parse_args()

    runner = PatternEvalRunner(provider_name=args.provider)
    results = runner.run_all(ids=args.ids)

    if args.json_out:
        print(json.dumps([asdict(r) for r in results], indent=2))
    else:
        runner.print_report(results)
        passed = sum(1 for r in results if r.ok)
        sys.exit(0 if passed == len(results) else 1)
