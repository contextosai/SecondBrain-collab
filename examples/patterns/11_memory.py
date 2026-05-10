"""ConversationMemory — persist and retrieve past interactions.

Demonstrates:
1. In-memory conversation history (no persistence)
2. SQLite-backed persistence across sessions
3. Keyword search over past interactions
4. as_retriever() — feed memory into RAGAgent
5. Combined: RAGAgent with memory-augmented retriever

All examples work offline with LocalEchoProvider (no API key needed).

Run with:
    python examples/patterns/11_memory.py
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from brain.providers import LocalEchoProvider
from brain.patterns import ReActAgent, RAGAgent, ConversationMemory

provider = LocalEchoProvider()

CORPUS = [
    "The API uses OAuth2 for authentication.",
    "Rate limit: 100 requests per minute.",
    "Webhooks require HMAC-SHA256 signatures.",
]


# ---------------------------------------------------------------------------
# 1. In-memory history
# ---------------------------------------------------------------------------


def demo_in_memory():
    print("=" * 60)
    print("1. In-memory conversation history")
    print("=" * 60)

    memory = ConversationMemory(max_recent=20)
    agent = ReActAgent(tools={}, provider=provider, max_steps=3)

    questions = [
        "What is RAG?",
        "How does retrieval work in RAG?",
        "What are the trade-offs vs fine-tuning?",
    ]

    for q in questions:
        result = agent.run(q)
        memory.add(task=q, answer=result.answer)
        print(f"  Q: {q[:50]}")
        print(f"  A: {result.answer[:80]}")
        print()

    print(f"  Memory has {len(memory.recent(10))} entries")
    print()


# ---------------------------------------------------------------------------
# 2. SQLite persistence
# ---------------------------------------------------------------------------


def demo_sqlite_persistence():
    print("=" * 60)
    print("2. SQLite-backed persistence")
    print("=" * 60)

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "memory.db"

        # Session 1: write entries
        mem1 = ConversationMemory(db_path=db_path)
        mem1.add("What is OAuth2?", "OAuth2 is an authorization framework.")
        mem1.add("What is JWT?", "JWT is a compact, URL-safe token format.")
        print(f"  Session 1: wrote {len(mem1.recent(10))} entries")

        # Session 2: read back from same DB
        mem2 = ConversationMemory(db_path=db_path)
        entries = mem2.recent(10)
        print(f"  Session 2: loaded {len(entries)} entries from disk")
        for e in entries:
            print(f"    Q: {e.task[:50]}")
    print()


# ---------------------------------------------------------------------------
# 3. Keyword search
# ---------------------------------------------------------------------------


def demo_search():
    print("=" * 60)
    print("3. Keyword search over memory")
    print("=" * 60)

    memory = ConversationMemory(max_recent=50)
    memory.add("What is OAuth2?", "OAuth2 is an authorization framework used for API access.")
    memory.add("What is JWT?", "JWT tokens carry claims and are signed with HMAC or RSA.")
    memory.add("What is RAG?", "RAG combines retrieval with generation for grounded answers.")
    memory.add("What is RLHF?", "RLHF uses human feedback to fine-tune language models.")

    results = memory.search("token authentication", top_k=2)
    print("  Search: 'token authentication'")
    for chunk in results:
        print(f"    {chunk[:100]}")
    print()


# ---------------------------------------------------------------------------
# 4. as_retriever() — plug memory into RAGAgent
# ---------------------------------------------------------------------------


def demo_as_retriever():
    print("=" * 60)
    print("4. as_retriever() — memory + corpus hybrid retriever")
    print("=" * 60)

    memory = ConversationMemory(max_recent=20)
    memory.add("What is OAuth2?", "OAuth2 is an authorization framework used for APIs.")
    memory.add("Rate limits?", "The API allows 100 requests per minute per key.")

    def base_retriever(query: str, top_k: int = 3) -> list[str]:
        q_lower = query.lower()
        words = set(q_lower.split())
        scored = sorted(CORPUS, key=lambda c: sum(w in c.lower() for w in words), reverse=True)
        return scored[:top_k]

    # memory_weight controls how many memory chunks are mixed in
    hybrid_retriever = memory.as_retriever(base_retriever, memory_weight=0.5)

    agent = RAGAgent(retriever=hybrid_retriever, provider=provider, top_k=4)
    result = agent.run("What auth method is used and what are the limits?")
    print(f"  ok={result.ok}  chunks={result.metadata.get('chunks_retrieved')}")
    print(f"  Answer: {result.answer[:120]}")
    print()


# ---------------------------------------------------------------------------
# 5. Combined: growing memory across multiple turns
# ---------------------------------------------------------------------------


def demo_multi_turn():
    print("=" * 60)
    print("5. Multi-turn conversation with memory")
    print("=" * 60)

    memory = ConversationMemory(max_recent=10)
    agent = ReActAgent(tools={}, provider=provider, max_steps=3)

    turns = [
        "What is the primary auth method?",
        "And what are the rate limits?",
        "Summarise what we've discussed so far",
    ]

    for i, question in enumerate(turns, 1):
        # On follow-up turns, include memory context in the task
        if i > 1:
            context_chunks = memory.search(question, top_k=2)
            context = "\n".join(context_chunks[:1])
            task = f"Context: {context}\n\nQuestion: {question}" if context else question
        else:
            task = question

        result = agent.run(task)
        memory.add(task=question, answer=result.answer)
        print(f"  Turn {i}: {question[:60]}")
        print(f"  Answer: {result.answer[:80]}")
        print()

    print(f"  Total memory entries: {len(memory.recent(20))}")
    print()


if __name__ == "__main__":
    demo_in_memory()
    demo_sqlite_persistence()
    demo_search()
    demo_as_retriever()
    demo_multi_turn()
    print("[ok] Memory demo complete.")
