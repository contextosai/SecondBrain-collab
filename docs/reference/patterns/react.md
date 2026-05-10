# ReAct Agent

The **ReAct** pattern (Yao et al., 2022) interleaves reasoning (*Thought*) and acting (*Action*) steps. The agent iterates until it reaches a *Final Answer* or exhausts `max_steps`.

## Usage

```python
from brain.patterns import ReActAgent

agent = ReActAgent(
    tools={"search": lambda q: f"[result: {q}]"},
    max_steps=6,
)
result = agent.run("What is the capital of France?")
print(result.answer)
```

## API Reference

::: brain.patterns.react.ReActAgent
    options:
      show_source: true
      members:
        - __init__
        - run

## Step Trace

Each iteration is captured in `result.steps`:

```python
for step in result.steps:
    print(f"[{step.index}] Thought: {step.thought}")
    print(f"       Action: {step.action}({step.action_input})")
    print(f"       Obs:    {step.observation}")
```

## When to Use

| Situation | Recommendation |
|---|---|
| Need real-time tool calls | ReAct |
| Output depends on external data | ReAct |
| Pure reasoning / no tools needed | Reflexion |
| Multiple data sources | MultiAgentOrchestrator |
