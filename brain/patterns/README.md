# brain/patterns — Agent Patterns Library

Thirteen production-ready agentic AI patterns, all governed by SecondBrain's kernel.
All patterns work offline with `LocalEchoProvider` — no API key required to develop and test.

## Patterns

| Pattern | File | What it does | Reference |
|---------|------|-------------|-----------|
| `ReActAgent` | `react.py` | Thought → Action → Observation loop | Yao et al., 2022 |
| `PlanAndExecuteAgent` | `plan_execute.py` | Decompose → Execute → Synthesize | Wang et al., 2023 |
| `ReflexionAgent` | `reflexion.py` | Generate → Self-critique → Reflect | Shinn et al., 2023 |
| `MultiAgentOrchestrator` | `multi_agent.py` | N parallel sub-agents → consensus | — |
| `RAGAgent` | `rag.py` | Retrieve → Augment → Generate | Lewis et al., 2020 |
| `StreamingReActAgent` | `streaming.py` | ReAct with generator interface (real-time events) | — |
| `HITLAgent` | `human_in_loop.py` | ReAct with per-tool human approval gates | — |
| `PatternChain` | `compose.py` | Sequential pattern piping (A → B → C) | — |
| `PatternRouter` | `compose.py` | Conditional dispatch to the right pattern | — |
| `AsyncReActAgent` | `async_patterns.py` | Non-blocking ReAct for async event loops | — |
| `AsyncRAGAgent` | `async_patterns.py` | Async RAG with sync or async retrievers | — |
| `run_concurrent()` | `async_patterns.py` | Run N agents in parallel with `asyncio.gather()` | — |

Plus composition helpers: `AsyncPatternChain`, `AsyncPatternRouter`, `AsyncReflexionAgent`, `AsyncPlanAndExecuteAgent`.

## Quick Start

```python
from brain.patterns import ReActAgent, RAGAgent, ReflexionAgent

# Works offline — no API key needed
agent = ReActAgent()
result = agent.run("What is the boiling point of water?")
print(result.answer)

# Add deterministic local tools
agent = ReActAgent(tools={"search": lambda q: f"[result: {q}]"})
result = agent.run("Summarize the local physics notes")

# Stream events in real time
from brain.patterns import StreamingReActAgent, EventKind
for event in StreamingReActAgent(tools={"search": my_search}).stream("Summarize AI notes"):
    if event.kind == EventKind.FINAL:
        print(event.text)

# Human-in-the-loop approval gates
from brain.patterns import HITLAgent, allow_all
agent = HITLAgent(tools={"delete": risky_fn}, review_fn=allow_all)
result = agent.run("Delete old records")
print(f"Approved: {result.approved_steps}, Rejected: {result.rejected_steps}")

# Chain patterns together
from brain.patterns import PatternChain
chain = PatternChain([RAGAgent(retriever=my_retriever), ReflexionAgent(max_iterations=2)])
result = chain.run("What is our authentication strategy?")

# Async parallel execution
import asyncio
from brain.patterns import AsyncReActAgent, run_concurrent

async def main():
    results = await run_concurrent([
        (AsyncReActAgent(tools={"search": web}), "AI safety notes"),
        (AsyncReActAgent(tools={"search": web}), "RAG design notes"),
    ])
    for r in results:
        print(r.answer)

asyncio.run(main())
```

## CLI

```bash
sb run react "What is the capital of France?"
sb run plan "Research transformer architectures"
sb run rag "What does our auth doc say?" --json
sb run chain "Summarise our API policy" --chain rag,reflexion
sb run stream "Summarize AI paper notes" --stream
sb run hitl "Delete records older than 90 days"

# Golden eval suite
sb eval patterns run
sb eval patterns list
```

## Shared Interface

Every pattern implements `BasePattern.run() -> PatternResult`:

```python
@dataclass
class PatternResult:
    answer: str           # final answer string
    steps: list[Step]     # trace of all intermediate steps
    iterations: int       # number of cycles/steps taken
    ok: bool              # True if completed without error
    error: str | None     # set if ok=False
    metadata: dict        # pattern-specific extras (e.g. RAG sources, chain steps)
```

## Choosing a Pattern

| Use case | Recommended pattern |
|----------|---------------------|
| Tool use / web search / code execution | `ReActAgent` |
| Multi-step research or complex tasks | `PlanAndExecuteAgent` |
| Structured output (JSON, code, essays) | `ReflexionAgent` |
| Parallelisable sub-tasks | `MultiAgentOrchestrator` |
| Question answering over a document corpus | `RAGAgent` |
| Streaming UI / progress callbacks | `StreamingReActAgent` |
| Actions touching real-world state | `HITLAgent` |
| Multi-step retrieval + refinement pipeline | `PatternChain` |
| One entry point, multiple strategies | `PatternRouter` |
| FastAPI / async event loops | `AsyncReActAgent` + `run_concurrent()` |

## Typed Tool Schemas

```python
from brain.patterns import tool, tools_to_dict, tools_to_openai_schemas

LOCAL_NOTES = {
    "rag": "RAG combines retrieval with generation over a bounded corpus.",
    "agents": "Agents should use tools through explicit schemas.",
}

@tool("Search local notes for relevant information")
def search(query: str) -> str:
    return LOCAL_NOTES.get(query.lower(), "Not found")

# Pass to any agent
agent = ReActAgent(tools=tools_to_dict([search]))

# Export to provider function-calling format
schemas = tools_to_openai_schemas([search])
```

## Conversation Memory

```python
from brain.patterns import ConversationMemory
from brain.patterns.memory import ConversationMemory

mem = ConversationMemory(max_recent=20, db_path="memory.db")  # persists across runs

# After each run, store the interaction
result = agent.run("What is OAuth2?")
mem.add("What is OAuth2?", result.answer)

# Use memory as an additional retrieval source
rag = RAGAgent(retriever=mem.as_retriever(base_retriever=corpus_fn, memory_weight=0.5))
```

## Versioned Prompt Registry

Override any pattern's prompts without modifying source files:

```python
from brain.patterns import registry, render

# List all registered prompts
for entry in registry.list(tag="react"):
    print(entry.name, entry.active_version)

# Render the active react system prompt
text = render("react.system", tool_names="search, fetch")

# Override for your use case
registry.override("react.system", "v2.0", """
You are a ReAct agent specialised in security research.
Tools: {tool_names}. Always cite CVEs found.
""")

# Diff versions
print(registry.diff("react.system", "1.0", "v2.0"))

# Roll back
registry.activate("react.system", "1.0")
```

Built-in prompts: `react.system`, `react.user`, `plan_execute.plan`, `plan_execute.execute`,
`reflexion.generate`, `reflexion.critique`, `reflexion.refine`, `rag.generate`,
`multi_agent.synthesize`, `hitl.resume`.

## Tracing

```python
from brain.patterns import TracedPattern, trace_pattern
from brain.obs.tracing import init_tracing

init_tracing(endpoint="http://localhost:6006/v1/traces")  # Arize Phoenix, Jaeger, etc.

agent = TracedPattern(
    ReActAgent(tools={"search": my_search}),
    name="prod_agent",
    attributes={"env": "prod", "team": "platform"},
)
result = agent.run("Research the latest AI safety papers")
print(result.metadata.get("latency_ms"))
```

## Testing

```python
from brain.patterns.testing import AgentHarness, MockProvider, assert_answer_contains

# High-level harness
def test_rag_agent():
    with AgentHarness(responses=["Based on context: OAuth2 is used."]) as h:
        h.rag("What auth?", corpus=["The API uses OAuth2."])
        h.assert_ok()
        h.assert_answer_contains("oauth2")

# Low-level mock
provider = MockProvider(responses=["Final Answer: Paris is the capital."])
agent = ReActAgent(tools={}, provider=provider)
result = agent.run("Capital of France?")
assert provider.call_count == 1
assert_answer_contains(result, "paris")
```

## Integration with SecondBrain Providers

```python
from brain.providers import make_provider
from brain.patterns import PlanAndExecuteAgent

provider = make_provider("anthropic", model=None)  # or "openai", "gemini", "ollama"
agent = PlanAndExecuteAgent(provider=provider)
```

## Integration with SecondBrain VectorStore

```python
from brain.state import VectorStore
from brain.config import get_settings
from brain.patterns import RAGAgent

settings = get_settings()
vs = VectorStore(settings.paths.chroma_dir, model_name=settings.retrieval.embedding_model)

agent = RAGAgent(
    retriever=lambda q, k=5: [c.text for c in vs.search(q, top_k=k)],
    top_k=8,
)
result = agent.run("What decisions did we make about the API in Q1?")
print(f"Cited {result.metadata['chunks_retrieved']} chunk(s)")
```

## Examples

```bash
python examples/patterns/01_react_agent.py
python examples/patterns/02_plan_execute.py
python examples/patterns/03_reflexion.py
python examples/patterns/04_multi_agent.py
python examples/patterns/05_rag_agent.py
python examples/patterns/06_composition.py   # PatternChain + PatternRouter + TracedPattern
python examples/patterns/07_async_fastapi.py  # AsyncReActAgent + FastAPI
python examples/patterns/08_streaming.py      # StreamingReActAgent event loop
python examples/patterns/09_hitl.py          # Human-in-the-Loop approval gates
python examples/patterns/10_tracing.py       # TracedPattern + OTEL
python examples/patterns/11_memory.py        # ConversationMemory
python examples/patterns/12_tools.py         # @tool decorator + schema export
python examples/patterns/13_testing.py       # MockProvider + AgentHarness (also a test suite)
```

## Tests

```bash
make test-patterns
# or
pytest tests/patterns/ -v
# or run the example as a test
pytest examples/patterns/13_testing.py
```

## Benchmarks

```bash
python brain/patterns/bench.py --runs 5
python brain/patterns/bench.py --json > bench.json
```

Covers all 10 pattern types including async concurrent execution.
