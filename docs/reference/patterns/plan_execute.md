# Plan & Execute Agent

The **Plan-and-Execute** pattern (Wang et al., 2023) separates planning from execution:
1. **Plan**: LLM generates a list of discrete steps.
2. **Execute**: Each step is run (tool call or LLM call) independently.
3. **Synthesise**: LLM merges results into a final answer.

## Usage

```python
from brain.patterns import PlanAndExecuteAgent

agent = PlanAndExecuteAgent(
    tools={"web_search": lambda q: f"[{q}]"},
    max_plan_steps=5,
)
result = agent.run("Summarise the latest AI safety research")
print(result.answer)
print(result.metadata["plan"])   # list of step descriptions
```

## API Reference

::: brain.patterns.plan_execute.PlanAndExecuteAgent
    options:
      show_source: true
      members:
        - __init__
        - run

## When to Use

| Situation | Recommendation |
|---|---|
| Long-horizon multi-step tasks | Plan & Execute |
| Steps are independent / parallelisable | Plan & Execute |
| Short single-turn Q&A | ReAct |
| Iterative self-improvement | Reflexion |
