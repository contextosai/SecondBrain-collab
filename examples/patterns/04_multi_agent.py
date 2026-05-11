#!/usr/bin/env python
"""Example 04 — MultiAgentOrchestrator: Parallel sub-agents with consensus.

Demonstrates:
- Spawning multiple specialist agents in parallel
- Each agent working on an independent sub-task
- Synthesis of all agent outputs into a final answer

Run:
    python examples/patterns/04_multi_agent.py

No API key needed — uses LocalEchoProvider by default.
"""

from __future__ import annotations


def _make_provider():
    from brain.providers import LocalEchoProvider

    print("[info] Using LocalEchoProvider (offline mode)\n")
    return LocalEchoProvider()


def main():
    from brain.patterns import MultiAgentOrchestrator, ReActAgent, SubTask

    provider = _make_provider()

    # Define specialist sub-agents
    def lookup(q: str) -> str:
        db = {
            "governance": "Governance in AI means policy-enforced, auditable execution with human approval gates.",  # noqa: E501
            "memory": "Multi-tier memory combines in-process working memory, SQLite episodic memory, and durable long-term storage.",  # noqa: E501
            "retrieval": "Hybrid retrieval combines vector similarity search with keyword (BM25) scoring, layer-weighted by source type.",  # noqa: E501
        }
        for key, val in db.items():
            if key in q.lower():
                return val
        return f"[no data for: {q}]"

    subtasks = [
        SubTask(
            name="governance_expert",
            task="Explain what makes SecondBrain's governance layer unique compared to other AI frameworks",  # noqa: E501
            pattern=ReActAgent(tools={"lookup": lookup}, provider=provider, max_steps=3),
        ),
        SubTask(
            name="memory_expert",
            task="Describe SecondBrain's three-tier memory system and when to use each tier",
            pattern=ReActAgent(tools={"lookup": lookup}, provider=provider, max_steps=3),
        ),
        SubTask(
            name="retrieval_expert",
            task="Explain how SecondBrain's hybrid retrieval works and why it beats pure vector search",  # noqa: E501
            pattern=ReActAgent(tools={"lookup": lookup}, provider=provider, max_steps=3),
        ),
    ]

    orch = MultiAgentOrchestrator(provider=provider, timeout_s=30.0)

    task = "Write a technical overview of SecondBrain's three core differentiators for an AI engineer audience"  # noqa: E501

    print("=" * 60)
    print("MultiAgentOrchestrator Demo")
    print("=" * 60)
    print(f"Task: {task}")
    print(f"Spawning {len(subtasks)} specialist agents in parallel...\n")

    result = orch.run(task, subtasks=subtasks)

    print(f"Synthesized Answer:\n{result.answer}\n")
    print(f"Agents run: {result.iterations}  |  ok={result.ok}")

    print("\n--- Sub-agent Results ---")
    for sr in result.metadata.get("sub_results", []):
        status = "ok" if sr["ok"] else "FAILED"
        print(f"  [{status}] {sr['name']}: {str(sr['answer'])[:80]}")


if __name__ == "__main__":
    main()
