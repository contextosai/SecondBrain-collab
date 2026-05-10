# Testing Agent Patterns

`brain.patterns.testing` provides first-class utilities for writing deterministic, fast, zero-API-key tests against any pattern.

## Why test patterns?

Real LLM providers are slow, costly, and non-deterministic. The testing module gives you:

- **`MockProvider`** — replay fixed strings as if they were LLM responses
- **`RecordingProvider`** — wrap any provider and capture every call for inspection
- **`AgentHarness`** — a one-liner context manager with built-in assertions
- **Assertion helpers** — `assert_ok`, `assert_answer_contains`, `assert_tool_called`, etc.

All utilities run offline — no API key required.

---

## MockProvider

```python
from brain.patterns import ReActAgent
from brain.patterns.testing import MockProvider

provider = MockProvider(responses=[
    "Thought: I should search\nAction: search\nAction Input: RAG",
    "Final Answer: RAG stands for Retrieval-Augmented Generation.",
])

agent = ReActAgent(
    tools={"search": lambda q: f"[result: {q}]"},
    provider=provider,
    max_steps=4,
)
result = agent.run("What is RAG?")
assert result.ok
print(provider.call_count)   # → 2
print(provider.call_log[0])  # → {"messages": [...], "tools": [...], ...}
```

Key behaviours:

| Feature | Details |
|---------|---------|
| Fixed responses | Cycles through `responses` list |
| `cycle=True` | Wraps around; `cycle=False` (default) repeats last response |
| `call_count` | Number of `generate()` calls so far |
| `call_log` | Full argument list for every call |
| `reset()` | Clears count and log without changing responses |
| `add_response(text)` | Append a response to the queue at runtime |

---

## RecordingProvider

Wraps any real (or mock) provider and records all interactions:

```python
from brain.patterns import ReflexionAgent
from brain.patterns.testing import MockProvider, RecordingProvider

inner = MockProvider(responses=["Draft.", "Refined draft."])
recorder = RecordingProvider(inner)

agent = ReflexionAgent(provider=recorder, max_iterations=2)
result = agent.run("Explain fine-tuning")

print(len(recorder.records))        # → 2 (one per LLM call)
print(recorder.total_input_tokens)  # → 0 with MockProvider (real provider: actual counts)
```

Useful for cost auditing and snapshot testing.

---

## Assertion helpers

```python
from brain.patterns.testing import (
    assert_ok,
    assert_answer_contains,
    assert_tool_called,
    assert_steps_taken,
    assert_iterations,
)

assert_ok(result)
assert_answer_contains(result, "rag", "retrieval")   # case-insensitive
assert_tool_called(result, "search")                 # checks result.steps[*].action
assert_steps_taken(result, min_steps=1, max_steps=5)
assert_iterations(result, min_iters=2)
```

All functions raise `AssertionError` with a descriptive message on failure — compatible with pytest, unittest, and any test runner.

---

## AgentHarness

The highest-level API — bundle everything into a context manager:

```python
from brain.patterns.testing import AgentHarness

def test_search_agent():
    with AgentHarness(responses=["Final Answer: RAG uses retrieval."]) as h:
        result = h.react("Explain RAG", tools={"search": lambda q: "[result]"})
        h.assert_ok()
        h.assert_answer_contains("rag")
```

Pattern factory methods on `AgentHarness`:

| Method | Pattern |
|--------|---------|
| `h.react(task, tools=..., max_steps=5)` | `ReActAgent` |
| `h.rag(task, corpus=..., top_k=3)` | `RAGAgent` |
| `h.reflexion(task, max_iterations=2)` | `ReflexionAgent` |
| `h.plan(task, max_plan_steps=3)` | `PlanAndExecuteAgent` |

Assertion methods:

| Method | Checks |
|--------|--------|
| `h.assert_ok(result=None)` | `result.ok == True` |
| `h.assert_answer_contains(result_or_kw, *kws)` | Keywords in answer |
| `h.assert_tool_called(tool_name, result=None)` | Tool appears in steps |
| `h.assert_call_count(n)` | Mock called exactly n times |

When `result` is omitted, assertion methods use `h.last_result`.

---

## Streaming capture

```python
from brain.patterns import StreamingReActAgent, EventKind
from brain.patterns.testing import MockProvider, capture_events

provider = MockProvider(responses=["Final Answer: Done!"])
agent = StreamingReActAgent(tools={}, provider=provider, max_steps=3)

events = capture_events(agent, "Summarise AI safety")
final = next(e for e in events if e.kind == EventKind.FINAL)
print(final.text)  # "Done!"
```

---

## Complete test example

```python
# tests/test_my_agent.py
import pytest
from brain.patterns.testing import AgentHarness, MockProvider, assert_answer_contains

def test_react_finds_answer():
    with AgentHarness(responses=[
        "Thought: search\nAction: web\nAction Input: transformer",
        "Final Answer: Transformers use self-attention mechanisms.",
    ]) as h:
        result = h.react("What is a transformer?", tools={"web": lambda q: "[wiki]"})
        h.assert_ok()
        h.assert_answer_contains("attention")

def test_rag_cites_corpus():
    corpus = ["The API rate limit is 100 req/min.", "Auth uses OAuth2 with JWT."]
    with AgentHarness(responses=["Based on context, OAuth2 is used with JWT tokens."]) as h:
        result = h.rag("What auth method is used?", corpus=corpus)
        h.assert_ok()
        h.assert_answer_contains("oauth2", "jwt")
```

---

## API Reference

::: brain.patterns.testing.MockProvider
    options:
      members: [__init__, generate, generate_stream, call_count, call_log, reset, add_response]

::: brain.patterns.testing.RecordingProvider
    options:
      members: [__init__, generate, records, total_input_tokens, total_output_tokens, clear]

::: brain.patterns.testing.AgentHarness
    options:
      members: [__init__, react, rag, reflexion, plan, assert_ok, assert_answer_contains, assert_tool_called, assert_call_count, last_result, all_results]

::: brain.patterns.testing.assert_ok
::: brain.patterns.testing.assert_answer_contains
::: brain.patterns.testing.assert_tool_called
::: brain.patterns.testing.assert_steps_taken
::: brain.patterns.testing.assert_iterations
::: brain.patterns.testing.capture_events
