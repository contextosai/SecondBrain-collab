# Reflexion Agent

**Reflexion** (Shinn et al., 2023) generates an answer, critiques it, then refines. The agent stops early if the critique finds no issues.

## Usage

```python
from brain.patterns import ReflexionAgent

agent = ReflexionAgent(max_iterations=3, early_stop=True)
result = agent.run("Explain the trade-offs between RAG and fine-tuning")
print(result.answer)
print(f"Refined {result.iterations} time(s)")
```

## API Reference

::: brain.patterns.reflexion.ReflexionAgent
    options:
      show_source: true
      members:
        - __init__
        - run

## Critique Format

The internal LLM is prompted to produce:

```
VERDICT: PASS|FAIL
ISSUES: <comma-separated list or "none">
SUGGESTION: <improvement hint>
```

If the LLM does not follow this format, the critique is treated as PASS (graceful degradation).

## When to Use

| Situation | Recommendation |
|---|---|
| Answer quality is critical | Reflexion |
| Need iterative self-correction | Reflexion |
| Real-time tool calls needed | ReAct |
| Multiple data sources | MultiAgentOrchestrator |
