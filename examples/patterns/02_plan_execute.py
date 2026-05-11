#!/usr/bin/env python
"""Example 02 — PlanAndExecuteAgent: Plan first, then execute step by step.

Demonstrates:
- Automatic task decomposition via LLM
- Sequential step execution with context forwarding
- Final synthesis across all step results

Run:
    python examples/patterns/02_plan_execute.py

No API key needed — uses LocalEchoProvider by default.
"""

from __future__ import annotations


def _make_provider():
    from brain.providers import LocalEchoProvider

    print("[info] Using LocalEchoProvider (offline mode)\n")
    return LocalEchoProvider()


def web_search(query: str) -> str:
    """Simulated web search."""
    results = {
        "langchain": "LangChain is an open-source framework for building LLM applications with chains and agents.",  # noqa: E501
        "crewai": "CrewAI is a multi-agent framework focused on role-based collaboration between AI agents.",  # noqa: E501
        "autogen": "AutoGen is Microsoft's framework for building LLM applications with conversational agents.",  # noqa: E501
        "secondbrain": "SecondBrain is a local-first cognitive runtime for knowledge, memory, and safe AI execution.",  # noqa: E501
    }
    for key, val in results.items():
        if key.lower() in query.lower():
            return val
    return f"[simulated search result for: {query}]"


def main():
    from brain.patterns import PlanAndExecuteAgent

    provider = _make_provider()
    agent = PlanAndExecuteAgent(
        tools={"web_search": web_search},
        provider=provider,
        max_plan_steps=5,
    )

    task = (
        "Compare SecondBrain with LangChain and CrewAI: "
        "search for each, identify key differences, and write a summary."
    )

    print("=" * 60)
    print("PlanAndExecuteAgent Demo")
    print("=" * 60)
    print(f"Task: {task}\n")

    result = agent.run(task)

    print(f"Answer:\n{result.answer}\n")
    print(f"Executed {result.iterations} steps  |  ok={result.ok}")

    print("\n--- Execution Plan ---")
    for step in result.steps:
        print(f"\n  Step {step.index + 1}: {step.action}")
        print(f"  Result: {step.observation[:120]}")


if __name__ == "__main__":
    main()
