# Async Patterns

All sync patterns have async equivalents that never block the event loop.
The key concurrency primitive is **`run_concurrent()`** — runs N agents with `asyncio.gather()`.

## Quick start

```python
import asyncio
from brain.patterns import AsyncReActAgent, AsyncRAGAgent, run_concurrent

# Single async agent
agent = AsyncReActAgent(tools={"search": my_search})
result = await agent.run("What is RAG?")

# Parallel agents — the main value-add
results = await run_concurrent([
    (AsyncReActAgent(tools={"search": web}), "Latest AI safety papers"),
    (AsyncRAGAgent(retriever=db_fn),         "Our Q1 auth decisions"),
])
for r in results:
    print(r.answer)
```

## FastAPI integration

```python
from fastapi import FastAPI
from brain.patterns import AsyncReActAgent, run_concurrent

app = FastAPI()
_agent = AsyncReActAgent(tools={"search": my_search})

@app.get("/ask")
async def ask(q: str):
    result = await _agent.run(q)
    return {"answer": result.answer, "ok": result.ok}

@app.get("/compare")
async def compare(q: str):
    results = await run_concurrent([
        (AsyncReActAgent(tools={"search": web}), q),
        (AsyncRAGAgent(retriever=db_fn),         q),
    ])
    return {"react": results[0].answer, "rag": results[1].answer}
```

## Async retriever

`AsyncRAGAgent` accepts both sync and `async def` retrievers:

```python
async def db_retriever(query: str, top_k: int = 3) -> list[str]:
    rows = await db.fetch("SELECT text FROM docs LIMIT $1", top_k)
    return [r.text for r in rows]

agent = AsyncRAGAgent(retriever=db_retriever)
result = await agent.run("What is our SLA?")
```

## Async chain

```python
from brain.patterns import AsyncPatternChain, AsyncRAGAgent, AsyncReflexionAgent

chain = AsyncPatternChain([
    AsyncRAGAgent(retriever=my_retriever),
    AsyncReflexionAgent(max_iterations=2),
])
result = await chain.run("What is our authentication strategy?")
```

## Async router

```python
from brain.patterns import AsyncPatternRouter

router = AsyncPatternRouter(
    routes={
        "sql":      AsyncRAGAgent(retriever=db_fn),
        "research": AsyncReActAgent(tools={"search": web}),
    },
    route_fn=lambda t: "sql" if "query" in t.lower() else "research",
)
result = await router.run("How many events last week?")
print(result.metadata["route"])  # "sql"
```

## API Reference

::: brain.patterns.async_patterns.run_concurrent

::: brain.patterns.async_patterns.AsyncReActAgent
    options:
      members: [__init__, run]

::: brain.patterns.async_patterns.AsyncRAGAgent
    options:
      members: [__init__, run]

::: brain.patterns.async_patterns.AsyncReflexionAgent
    options:
      members: [__init__, run]

::: brain.patterns.async_patterns.AsyncPlanAndExecuteAgent
    options:
      members: [__init__, run]

::: brain.patterns.async_patterns.AsyncPatternChain
    options:
      members: [__init__, run]

::: brain.patterns.async_patterns.AsyncPatternRouter
    options:
      members: [__init__, run]

## Sync vs Async comparison

| Sync | Async | When to use async |
|------|-------|-------------------|
| `ReActAgent` | `AsyncReActAgent` | FastAPI, async event loops |
| `RAGAgent` | `AsyncRAGAgent` | Async DB/API retrievers |
| `ReflexionAgent` | `AsyncReflexionAgent` | Async pipelines |
| `PatternChain` | `AsyncPatternChain` | Sequential async steps |
| `PatternRouter` | `AsyncPatternRouter` | Async routing logic |
| `MultiAgentOrchestrator` | `run_concurrent()` | True parallel execution |
