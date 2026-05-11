#!/usr/bin/env python
"""Example 01 — ReActAgent: Reasoning + Acting.

Demonstrates:
- Creating a ReActAgent with custom tools
- Running a multi-step reasoning task
- Inspecting the step trace

Run:
    python examples/patterns/01_react_agent.py

No API key needed — uses LocalEchoProvider.
"""

from __future__ import annotations


# --------------------------------------------------------------------------
# Offline-safe provider
# --------------------------------------------------------------------------
def _make_provider():
    from brain.providers import LocalEchoProvider

    print("[info] Using LocalEchoProvider (offline mode)\n")
    return LocalEchoProvider()


# --------------------------------------------------------------------------
# Define some simple tools
# --------------------------------------------------------------------------
_KNOWLEDGE_BASE = {
    "python": "Python is a high-level, interpreted programming language created by Guido van Rossum in 1991.",  # noqa: E501
    "rag": "RAG (Retrieval-Augmented Generation) combines document retrieval with LLM generation to produce grounded answers.",  # noqa: E501
    "llm": "Large Language Models (LLMs) are neural networks trained on vast text corpora to generate human-like text.",  # noqa: E501
    "react": "ReAct is an agent pattern that interleaves reasoning (Thought) with action (Action/Observation) steps.",  # noqa: E501
}


def knowledge_lookup(query: str) -> str:
    """Look up a concept in the knowledge base."""
    query_lower = query.lower()
    for key, value in _KNOWLEDGE_BASE.items():
        if key in query_lower:
            return value
    return f"No entry found for '{query}'. Available topics: {', '.join(_KNOWLEDGE_BASE.keys())}"


def word_count(text: str) -> str:
    """Count words in a string."""
    words = len(text.split())
    return f"'{text[:40]}...' has {words} word(s)"


def calculator(expression: str) -> str:
    """Safely evaluate a simple arithmetic expression."""
    allowed = set("0123456789 +-*/().")
    if not all(c in allowed for c in expression):
        return "Error: only basic arithmetic allowed"
    try:
        result = eval(expression, {"__builtins__": {}})  # noqa: S307
        return str(result)
    except Exception as exc:
        return f"Calculation error: {exc}"


# --------------------------------------------------------------------------
# Run the demo
# --------------------------------------------------------------------------
def main():
    from brain.patterns import ReActAgent

    tools = {
        "knowledge_lookup": knowledge_lookup,
        "word_count": word_count,
        "calculator": calculator,
    }

    provider = _make_provider()
    agent = ReActAgent(tools=tools, provider=provider, max_steps=6)

    task = (
        "Look up what RAG is, then count the words in the definition, "
        "then calculate 2 * <word_count>."
    )

    print("=" * 60)
    print("ReActAgent Demo")
    print("=" * 60)
    print(f"Task: {task}\n")

    result = agent.run(task)

    print(f"Answer: {result.answer}")
    print(f"Steps:  {result.iterations}")
    print(f"OK:     {result.ok}")
    if result.error:
        print(f"Error:  {result.error}")

    print("\n--- Step Trace ---")
    for step in result.steps:
        print(f"\n[Step {step.index}]")
        if step.thought:
            print(f"  Thought:      {step.thought[:100]}")
        if step.action:
            print(f"  Action:       {step.action}")
            print(f"  Input:        {step.action_input[:80]}")
        if step.observation:
            print(f"  Observation:  {step.observation[:100]}")


if __name__ == "__main__":
    main()
