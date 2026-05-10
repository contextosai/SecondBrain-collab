"""Streaming ReAct agent — real-time event loop.

Demonstrates:
1. StreamingReActAgent yielding PatternEvents in real time
2. Filtering by EventKind (THOUGHT, ACTION, OBSERVATION, FINAL)
3. Building a live progress reporter from the event stream
4. run() fallback — StreamingReActAgent also implements the standard interface

All examples work offline with LocalEchoProvider (no API key needed).

Run with:
    python examples/patterns/08_streaming.py
"""

from __future__ import annotations

from brain.providers import LocalEchoProvider
from brain.patterns import StreamingReActAgent, EventKind

provider = LocalEchoProvider()

CORPUS = {
    "search": lambda q: f"[Search results for '{q}': relevant AI safety information]",
    "summarise": lambda text: f"[Summary: {text[:80]}...]",
}

# ---------------------------------------------------------------------------
# 1. Basic streaming — print each event as it arrives
# ---------------------------------------------------------------------------


def demo_basic_stream():
    print("=" * 60)
    print("1. Basic streaming")
    print("=" * 60)

    agent = StreamingReActAgent(tools=CORPUS, provider=provider, max_steps=4)

    for event in agent.stream("What are the key challenges in AI alignment?"):
        kind_label = event.kind.value.upper()
        preview = event.text[:80].replace("\n", " ")
        print(f"  [{kind_label:12}] {preview}")

    print()


# ---------------------------------------------------------------------------
# 2. Live progress reporter — only show meaningful events
# ---------------------------------------------------------------------------


def demo_progress_reporter():
    print("=" * 60)
    print("2. Live progress reporter")
    print("=" * 60)

    agent = StreamingReActAgent(tools=CORPUS, provider=provider, max_steps=4)
    step = 0

    for event in agent.stream("Search for recent breakthroughs in retrieval-augmented generation"):
        if event.kind == EventKind.THOUGHT:
            step += 1
            print(f"  Step {step}: thinking...")
        elif event.kind == EventKind.ACTION:
            print(f"  Step {step}: calling tool '{event.text.strip()}'")
        elif event.kind == EventKind.OBSERVATION:
            print(f"  Step {step}: got observation ({len(event.text)} chars)")
        elif event.kind == EventKind.FINAL:
            print(f"\n  Final answer ({len(event.text)} chars):")
            print(f"  {event.text[:120]}")
        elif event.kind == EventKind.ERROR:
            print(f"  ERROR: {event.text}")

    print()


# ---------------------------------------------------------------------------
# 3. Collect all events then inspect
# ---------------------------------------------------------------------------


def demo_collect_then_inspect():
    print("=" * 60)
    print("3. Collect then inspect")
    print("=" * 60)

    agent = StreamingReActAgent(tools=CORPUS, provider=provider, max_steps=4)
    events = list(agent.stream("Summarise the history of language models"))

    by_kind: dict[str, list[str]] = {}
    for e in events:
        by_kind.setdefault(e.kind.value, []).append(e.text)

    for kind, texts in by_kind.items():
        print(f"  {kind.upper():14}: {len(texts)} event(s)")

    final_events = [e for e in events if e.kind == EventKind.FINAL]
    if final_events:
        print(f"\n  Answer: {final_events[-1].text[:120]}")

    print()


# ---------------------------------------------------------------------------
# 4. run() — standard interface (no streaming)
# ---------------------------------------------------------------------------


def demo_run_interface():
    print("=" * 60)
    print("4. run() standard interface")
    print("=" * 60)

    agent = StreamingReActAgent(tools=CORPUS, provider=provider, max_steps=4)
    result = agent.run("What is RLHF?")
    print(f"  ok={result.ok}  iterations={result.iterations}")
    print(f"  Answer: {result.answer[:120]}")
    print()


if __name__ == "__main__":
    demo_basic_stream()
    demo_progress_reporter()
    demo_collect_then_inspect()
    demo_run_interface()
    print("[ok] Streaming demo complete.")
