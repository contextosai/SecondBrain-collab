#!/usr/bin/env python
"""Example 03 — ReflexionAgent: Self-critique and retry loop.

Demonstrates:
- Generating an initial answer
- Self-critique with structured VERDICT/ISSUES/SUGGESTION format
- Iterative improvement up to max_iterations times
- Inspecting what changed between iterations

Run:
    python examples/patterns/03_reflexion.py

No API key needed — uses LocalEchoProvider by default.
"""

from __future__ import annotations


def _make_provider():
    from brain.providers import LocalEchoProvider

    print("[info] Using LocalEchoProvider (offline mode)\n")
    return LocalEchoProvider()


def main():
    from brain.patterns import ReflexionAgent

    provider = _make_provider()
    agent = ReflexionAgent(provider=provider, max_iterations=3, early_stop=True)

    task = (
        "Explain the difference between RAG and fine-tuning for LLMs. "
        "Your explanation should cover: (1) when to use each, "
        "(2) the main trade-offs, (3) cost implications. "
        "Be concise — aim for 3 paragraphs."
    )

    print("=" * 60)
    print("ReflexionAgent Demo")
    print("=" * 60)
    print(f"Task: {task}\n")

    result = agent.run(task)

    print(f"Final Answer (after {result.iterations} iteration(s)):\n")
    print(result.answer)
    print(f"\nok={result.ok}")

    if result.steps:
        print("\n--- Critique History ---")
        for step in result.steps:
            print(f"\n[Iteration {step.index}]")
            print(f"  Critique summary: {step.thought[:120]}")


if __name__ == "__main__":
    main()
