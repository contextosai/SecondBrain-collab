# Pattern Composition

Two primitives for building multi-step agentic pipelines out of simpler patterns.

## PatternChain — sequential piping

```python
from brain.patterns import PatternChain, RAGAgent, ReflexionAgent

chain = PatternChain([
    RAGAgent(retriever=my_retriever),          # step 1: retrieve context
    ReflexionAgent(max_iterations=2),          # step 2: self-critique
])
result = chain.run("What is our auth strategy?")
print(result.answer)

# Inspect per-step results
for step in result.metadata["chain_steps"]:
    print(f"[{step['pattern']}] {step['answer'][:80]}")
```

### Custom transform

By default, the previous pattern's `answer` becomes the next task. Override with `transform_fn`:

```python
chain = PatternChain(
    [rag_agent, reflexion_agent],
    transform_fn=lambda result, i: f"Improve this answer: {result.answer}",
)
```

### Failure handling

```python
# Stop on first failure (default)
chain = PatternChain([p1, p2], stop_on_failure=True)

# Continue even if a step fails
chain = PatternChain([p1, p2], stop_on_failure=False)
```

## PatternRouter — conditional dispatch

```python
from brain.patterns import PatternRouter, RAGAgent, ReActAgent

router = PatternRouter(
    routes={
        "sql":      RAGAgent(retriever=db_retriever),
        "research": ReActAgent(tools={"search": web_search}),
    },
    route_fn=lambda task: "sql" if "SELECT" in task.upper() else "research",
    default="research",
)

result = router.run("How many events were logged last week?")
print(result.metadata["route"])    # "sql"
print(result.metadata["pattern"]) # "RAGAgent"
```

## API Reference

::: brain.patterns.compose.PatternChain
    options:
      show_source: true
      members:
        - __init__
        - run

::: brain.patterns.compose.PatternRouter
    options:
      show_source: true
      members:
        - __init__
        - run

::: brain.patterns.compose.ChainStepRecord

## Composition patterns

| Pipeline | When to use |
|----------|-------------|
| RAG → Reflexion | Retrieve context, then self-critique the answer |
| PlanExecute → RAG | Plan steps, then retrieve evidence for each |
| Router → Chain | Route to a multi-step pipeline by query type |
| Chain → HITL | Run steps, then require human approval of the final action |
