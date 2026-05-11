"""Testing utilities — deterministic, zero-API-key agent tests.

Demonstrates:
1. MockProvider — replay fixed responses
2. RecordingProvider — capture every call
3. AgentHarness — high-level test context manager
4. Standalone assertion helpers
5. Snapshot testing with RecordingProvider
6. capture_events() for StreamingReActAgent

All examples work offline (this whole file IS the test suite).

Run with:
    python examples/patterns/13_testing.py
    # Or: pytest examples/patterns/13_testing.py
"""

from __future__ import annotations

from brain.patterns import (
    EventKind,
    ReActAgent,
    ReflexionAgent,
    StreamingReActAgent,
)
from brain.patterns.testing import (
    AgentHarness,
    MockProvider,
    RecordingProvider,
    assert_answer_contains,
    assert_iterations,
    assert_ok,
    capture_events,
)

# ---------------------------------------------------------------------------
# 1. MockProvider — basic usage
# ---------------------------------------------------------------------------


def demo_mock_provider():
    print("=" * 60)
    print("1. MockProvider — programmatic responses")
    print("=" * 60)

    provider = MockProvider(
        responses=[
            "Thought: I need to search\nAction: search\nAction Input: RAG papers",
            "Final Answer: RAG (Retrieval-Augmented Generation) was introduced by Lewis et al. (2020).",  # noqa: E501
        ]
    )

    agent = ReActAgent(
        tools={"search": lambda q: f"[top-5 papers on {q}]"},
        provider=provider,
        max_steps=4,
    )
    result = agent.run("Who introduced RAG?")
    print(f"  ok={result.ok}  provider_calls={provider.call_count}")
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 2. RecordingProvider — snapshot testing
# ---------------------------------------------------------------------------


def demo_recording_provider():
    print("=" * 60)
    print("2. RecordingProvider — capture and inspect calls")
    print("=" * 60)

    inner = MockProvider(responses=["Draft answer.", "Refined answer."], cycle=True)
    recorder = RecordingProvider(inner)

    agent = ReflexionAgent(provider=recorder, max_iterations=2)
    result = agent.run("Explain the transformer architecture")

    print(f"  ok={result.ok}  LLM calls recorded: {len(recorder.records)}")
    for rec in recorder.records:
        n_msgs = len(rec.messages)
        print(f"    call {rec.call_index}: {n_msgs} messages → '{rec.result_text[:50]}...'")
    print()


# ---------------------------------------------------------------------------
# 3. AgentHarness — high-level context manager
# ---------------------------------------------------------------------------


def demo_agent_harness():
    print("=" * 60)
    print("3. AgentHarness — batteries-included test fixture")
    print("=" * 60)

    with AgentHarness(responses=["Based on context: OAuth2 is used with JWT tokens."]) as h:
        result = h.rag(
            "What authentication method is used?",
            corpus=["The API uses OAuth2. Tokens are JWT and expire after 1 hour."],
        )
        h.assert_ok()
        h.assert_answer_contains("oauth2")
        print(f"  ok={result.ok}  provider_calls={h.provider.call_count}")
        print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 4. Standalone assertions
# ---------------------------------------------------------------------------


def demo_assertions():
    print("=" * 60)
    print("4. Standalone assertion helpers")
    print("=" * 60)

    provider = MockProvider(
        responses=["Final Answer: Paris is the capital of France."],
        cycle=True,
    )
    agent = ReActAgent(tools={}, provider=provider, max_steps=3)
    result = agent.run("What is the capital of France?")

    assert_ok(result)
    assert_answer_contains(result, "paris", "france")
    assert_iterations(result, min_iters=1)

    print(f"  All assertions passed for: '{result.answer[:60]}'")
    print()


# ---------------------------------------------------------------------------
# 5. capture_events — streaming test helper
# ---------------------------------------------------------------------------


def demo_capture_events():
    print("=" * 60)
    print("5. capture_events() — inspect streaming pipeline")
    print("=" * 60)

    provider = MockProvider(responses=["Final Answer: Done processing."])
    agent = StreamingReActAgent(tools={}, provider=provider, max_steps=3)

    events = capture_events(agent, "Summarise AI safety research")
    by_kind = {}
    for e in events:
        by_kind[e.kind] = by_kind.get(e.kind, 0) + 1

    print(f"  Total events: {len(events)}")
    for kind, count in by_kind.items():
        print(f"    {kind.value}: {count}")

    final = next((e for e in events if e.kind == EventKind.FINAL), None)
    if final:
        print(f"  Final: {final.text[:80]}")
    print()


# ---------------------------------------------------------------------------
# pytest test functions — these run via `pytest examples/patterns/13_testing.py`
# ---------------------------------------------------------------------------


def test_react_finds_answer():
    with AgentHarness(responses=["Final Answer: RAG uses retrieval + generation."]) as h:
        h.react("What is RAG?")
        h.assert_ok()
        h.assert_answer_contains("rag")


def test_rag_cites_corpus():
    corpus = ["OAuth2 is used for authentication.", "Rate limit: 100 req/min."]
    with AgentHarness(responses=["Based on context: OAuth2 is the auth method."]) as h:
        h.rag("What auth method?", corpus=corpus)
        h.assert_ok()
        h.assert_answer_contains("oauth2")


def test_reflexion_iterates():
    with AgentHarness(responses=["Draft.", "Refined draft."], cycle=True) as h:
        result = h.reflexion("Explain fine-tuning", max_iterations=2)
        h.assert_ok()
        assert_iterations(result, min_iters=2)


def test_mock_provider_cycles():
    p = MockProvider(responses=["A", "B", "C"], cycle=True)
    msgs = [{"role": "user", "content": "hi"}]
    texts = [p.generate(msgs, []).text for _ in range(6)]
    assert texts == ["A", "B", "C", "A", "B", "C"]


def test_recording_captures_all_calls():
    inner = MockProvider(responses=["x"], cycle=True)
    rec = RecordingProvider(inner)
    for _ in range(3):
        rec.generate([{"role": "user", "content": "hi"}], [])
    assert len(rec.records) == 3


if __name__ == "__main__":
    demo_mock_provider()
    demo_recording_provider()
    demo_agent_harness()
    demo_assertions()
    demo_capture_events()
    print("[ok] Testing demo complete.")
    print("Run as test suite: pytest examples/patterns/13_testing.py")
