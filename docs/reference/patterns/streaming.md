# Streaming ReAct Agent

`StreamingReActAgent` wraps the ReAct pattern with a generator interface. Instead of blocking until a final answer, it **yields `PatternEvent` objects** as the agent reasons and acts — ideal for real-time UIs, progress bars, and streaming APIs.

## Usage

```python
from brain.patterns import StreamingReActAgent, EventKind

agent = StreamingReActAgent(
    tools={"search": lambda q: f"[result: {q}]"},
    max_steps=6,
)

for event in agent.stream("What is the state of AI safety research?"):
    if event.kind == EventKind.THOUGHT:
        print(f"  thinking... {event.text}")
    elif event.kind == EventKind.ACTION:
        print(f"  calling {event.action}({event.action_input})")
    elif event.kind == EventKind.OBSERVATION:
        print(f"  observed: {event.text}")
    elif event.kind == EventKind.FINAL:
        print(f"\nAnswer: {event.text}")
    elif event.kind == EventKind.ERROR:
        print(f"Error: {event.text}")
```

## Blocking interface

`run()` aggregates the stream into a `PatternResult` — same interface as `ReActAgent`:

```python
result = agent.run("What is RAG?")
print(result.answer)
print(result.metadata["streaming"])   # True
```

## API Reference

::: brain.patterns.streaming.StreamingReActAgent
    options:
      show_source: true
      members:
        - __init__
        - stream
        - run

::: brain.patterns.streaming.PatternEvent

::: brain.patterns.streaming.EventKind

## Event sequence

For a typical two-step ReAct run:

```
STEP_START(0) → THOUGHT → ACTION → OBSERVATION →
STEP_START(1) → THOUGHT → FINAL
```

The generator always terminates with either `FINAL` or `ERROR`.

## When to Use

| Situation | Recommendation |
|---|---|
| Streaming UI (chat, terminal) | StreamingReActAgent |
| Progress callbacks needed | StreamingReActAgent |
| Simple blocking call | ReActAgent |
| Requires human approval | HITLAgent |
