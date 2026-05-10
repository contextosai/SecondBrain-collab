# Cookbook

Copy-paste recipes using `brain.patterns`. All run offline with `LocalEchoProvider` — set an API key to use a real model.

---

## Recipe 1: Research Assistant (20 lines)

A ReAct agent that researches a topic by searching, reading, and synthesising.

```python
from brain.patterns import ReActAgent

def search(query: str) -> str:
    # Replace with: requests.get("https://api.search.com", params={"q": query}).text
    return f"[Search result for '{query}': relevant information here]"

def read_page(url: str) -> str:
    # Replace with: requests.get(url).text[:2000]
    return f"[Page content from {url}: detailed information here]"

agent = ReActAgent(
    tools={"search": search, "read_page": read_page},
    max_steps=6,
)

result = agent.run(
    "Research the current state of retrieval-augmented generation: "
    "key papers, production systems, and open problems."
)
print(result.answer)
print(f"\n{result.iterations} steps taken")
```

---

## Recipe 2: Code Reviewer (10 lines)

A Reflexion agent that reviews code and iteratively improves its critique.

```python
from brain.patterns import ReflexionAgent

agent = ReflexionAgent(max_iterations=2, early_stop=True)

code = """
def calculate_average(numbers):
    total = 0
    for n in numbers:
        total = total + n
    return total / len(numbers)
"""

result = agent.run(
    f"Review this Python function for correctness, edge cases, and style:\n\n{code}"
)
print(result.answer)
print(f"\nRefined over {result.iterations} critique cycle(s)")
```

---

## Recipe 3: Document Q&A Bot (25 lines)

A RAGAgent over a local directory of markdown files.

```python
import os
from pathlib import Path
from brain.patterns import RAGAgent

# Simple keyword retriever over local files
def make_file_retriever(docs_dir: str):
    docs = []
    for path in Path(docs_dir).rglob("*.md"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        docs.append((path.name, text))

    def retriever(query: str, top_k: int = 3) -> list[str]:
        q_words = set(query.lower().split())
        scored = sorted(
            docs,
            key=lambda d: sum(w in d[1].lower() for w in q_words),
            reverse=True,
        )
        return [f"[{name}]\n{text[:800]}" for name, text in scored[:top_k]]

    return retriever

agent = RAGAgent(
    retriever=make_file_retriever("vault/"),
    top_k=5,
    include_sources=True,
)

result = agent.run("What are my open decisions about the API?")
print(result.answer)
print(f"\nSources: {[s[:40] for s in result.metadata.get('sources', [])]}")
```

---

## Recipe 4: Meeting Summariser (15 lines)

Plan-and-Execute agent that extracts action items, decisions, and risks from a transcript.

```python
from brain.patterns import PlanAndExecuteAgent

agent = PlanAndExecuteAgent(max_plan_steps=4)

transcript = """
Alice: We need to ship the new auth system by Friday.
Bob: I'll own the migration script. Need sign-off from security first.
Carol: The performance tests showed 15% regression — we should delay.
Alice: Agreed. New deadline is next Wednesday. Bob, can you loop in Dan on security?
Bob: Will do. I'll send a summary by EOD.
"""

result = agent.run(
    f"Analyse this meeting transcript and produce:\n"
    f"1. Action items with owners\n"
    f"2. Decisions made\n"
    f"3. Risks identified\n\n"
    f"Transcript:\n{transcript}"
)
print(result.answer)
```

---

## Recipe 5: Parallel Data Pipeline (30 lines)

MultiAgentOrchestrator that processes multiple data sources concurrently.

```python
from brain.patterns import MultiAgentOrchestrator, RAGAgent, SubTask

SOURCES = {
    "docs": ["The API uses OAuth2 for authentication.", "Rate limit: 100 req/min."],
    "issues": ["Issue #42: Auth token expires too quickly.", "Issue #55: Rate limit hit in prod."],
    "metrics": ["P99 latency: 450ms. Error rate: 0.3%. Uptime: 99.7%."],
}

def make_retriever(chunks: list[str]):
    return lambda q, k=3: chunks[:k]

subtasks = [
    SubTask(
        name=source_name,
        task=f"Summarise key information about our API from {source_name}",
        pattern=RAGAgent(retriever=make_retriever(chunks), top_k=3),
    )
    for source_name, chunks in SOURCES.items()
]

orch = MultiAgentOrchestrator(n_decompose=3, timeout_s=30.0)
result = orch.run(
    "Produce a comprehensive API health report combining docs, issues, and metrics",
    subtasks=subtasks,
)

print(result.answer)
print(f"\n{result.iterations} data sources processed in parallel")
for sr in result.metadata.get("sub_results", []):
    print(f"  [{sr['name']}] ok={sr['ok']}")
```

---

## Recipe 6: Multi-Provider Fallback (15 lines)

Use SecondBrain's `ProviderChain` for automatic failover across LLM providers.

```python
from brain.providers import make_provider_chain, LocalEchoProvider
from brain.patterns import ReActAgent

# Tries Anthropic first, falls back to OpenAI, then local echo
try:
    provider = make_provider_chain(["anthropic", "openai", "local"])
except Exception:
    provider = LocalEchoProvider()

agent = ReActAgent(
    tools={"search": lambda q: f"[result: {q}]"},
    provider=provider,
    max_steps=5,
)

result = agent.run("Explain the trade-offs between RAG and fine-tuning")
print(result.answer)
# If Anthropic is down, automatically retried with OpenAI, then local
```

---

## Recipe 7: Governed Agent with Budget (20 lines)

Use the SecondBrain kernel's `RunBudget` to cap LLM spend.

```python
from brain.patterns import ReActAgent
from brain.kernel import RunContext, RunBudget

# Budget: max 5 tool calls, 2000 input tokens, 30s wall time
budget = RunBudget(
    max_tool_calls=5,
    max_input_tokens=2000,
    max_wall_time_sec=30,
)
ctx = RunContext.create(
    agent_name="research_agent",
    intent="research RAG",
    budget=budget,
)

agent = ReActAgent(
    tools={"search": lambda q: f"[result: {q}]"},
    max_steps=5,
)

result = agent.run("Research RAG vs fine-tuning trade-offs")
print(result.answer)
print(f"Budget used: {ctx.budget.tool_calls_used} tool calls")
```

---

## Recipe 8: SecondBrain VectorStore + RAGAgent (10 lines)

Plug SecondBrain's own vector store into RAGAgent for vault-grounded answers.

```python
from brain.patterns import RAGAgent

# After running: sb ingest vault/ && sb context index
from brain.state import VectorStore
from brain.config import get_settings

settings = get_settings()
vs = VectorStore(settings.paths.chroma_dir, model_name=settings.retrieval.embedding_model)

agent = RAGAgent(
    retriever=lambda q, k=5: [c.text for c in vs.search(q, top_k=k)],
    top_k=8,
)

result = agent.run("What decisions did we make about the authentication system?")
print(result.answer)
print(f"Cited {result.metadata['chunks_retrieved']} chunk(s) from your vault")
```

---

---

## Recipe 9: Pattern Chain — Retrieve Then Refine (10 lines)

RAGAgent retrieves grounded context; ReflexionAgent self-critiques the answer.

```python
from brain.patterns import PatternChain, RAGAgent, ReflexionAgent

corpus = ["The API uses OAuth2.", "Rate limit: 100 req/min.", "Webhooks require HMAC-SHA256."]
retriever = lambda q, k=3: [c for c in corpus if any(w in c.lower() for w in q.lower().split())] or corpus[:k]

chain = PatternChain([
    RAGAgent(retriever=retriever, top_k=3),
    ReflexionAgent(max_iterations=2, early_stop=True),
])

result = chain.run("What security mechanisms does the API use?")
print(result.answer)
print(f"\n{result.metadata['chain_length']}-step chain, {result.iterations} total LLM calls")
```

---

## Recipe 10: Pattern Router — One Endpoint, Many Strategies (15 lines)

Route queries to the right pattern based on intent.

```python
from brain.patterns import PatternRouter, RAGAgent, ReActAgent, ReflexionAgent

ROUTES = {
    "data":     RAGAgent(retriever=lambda q, k=3: ["Events: 1,423 ingested last week"]),
    "research": ReActAgent(tools={"search": lambda q: f"[search: {q}]"}, max_steps=4),
    "explain":  ReflexionAgent(max_iterations=2),
}

def route(task: str) -> str:
    task_l = task.lower()
    if any(k in task_l for k in ("how many", "count", "list", "show")):
        return "data"
    if any(k in task_l for k in ("what is", "explain", "define")):
        return "explain"
    return "research"

router = PatternRouter(routes=ROUTES, route_fn=route, default="research")

for q in ["How many events last week?", "Explain vector embeddings", "Latest AI safety news"]:
    r = router.run(q)
    print(f"[{r.metadata['route']:8}] {q!r[:40]} → {r.answer[:60]}")
```

---

---

## Recipe 11: Async Parallel Agents (15 lines)

Run N agents concurrently with `run_concurrent()` — the async equivalent of `MultiAgentOrchestrator`.

```python
import asyncio
from brain.patterns import AsyncReActAgent, AsyncRAGAgent, run_concurrent

corpus = ["SecondBrain is local-first.", "It supports Anthropic, OpenAI, Gemini, Ollama."]

async def main():
    results = await run_concurrent([
        (AsyncReActAgent(tools={"search": lambda q: f"[{q}]"}),
         "What is the latest in AI safety?"),
        (AsyncRAGAgent(retriever=lambda q, k=3: corpus[:k], include_sources=True),
         "What providers does SecondBrain support?"),
        (AsyncReActAgent(),
         "Explain retrieval-augmented generation in one sentence"),
    ])
    for i, r in enumerate(results):
        print(f"[{i}] {r.answer[:120]}")

asyncio.run(main())
```

---

## Recipe 12: FastAPI Async Endpoint (20 lines)

Expose a pattern as a non-blocking FastAPI route.

```python
# pip install fastapi uvicorn
from fastapi import FastAPI
from brain.patterns import AsyncReActAgent, AsyncRAGAgent, run_concurrent

app = FastAPI()
corpus = ["Our SLA is 99.9% uptime.", "Auth uses OAuth2 with 1-hour token expiry."]

_react = AsyncReActAgent(tools={"search": lambda q: f"[result: {q}]"})
_rag   = AsyncRAGAgent(retriever=lambda q, k=3: corpus[:k], include_sources=True)

@app.get("/ask")
async def ask(q: str):
    result = await _react.run(q)
    return {"answer": result.answer, "ok": result.ok}

@app.get("/compare")
async def compare(q: str):
    results = await run_concurrent([(_react, q), (_rag, q)])
    return {
        "react": results[0].answer,
        "rag":   results[1].answer,
        "sources": results[1].metadata.get("sources", []),
    }
# uvicorn myapp:app --reload
```

---

## Recipe 13: Testing Agents (15 lines)

Write deterministic, zero-API-key tests with `AgentHarness` and `MockProvider`.

```python
from brain.patterns.testing import AgentHarness, MockProvider, assert_answer_contains

# High-level: AgentHarness bundles provider + assertions
def test_react_agent():
    with AgentHarness(responses=["Final Answer: RAG uses retrieval + generation."]) as h:
        result = h.react("Explain RAG", tools={"search": lambda q: f"[{q}]"})
        h.assert_ok()
        h.assert_answer_contains("retrieval")

# Low-level: MockProvider gives you full control
def test_rag_agent():
    from brain.patterns import RAGAgent

    provider = MockProvider(responses=["Based on context: OAuth2 is used."])
    corpus = ["The API uses OAuth2 for auth.", "Tokens expire after 1 hour."]
    agent = RAGAgent(retriever=lambda q, k=3: corpus[:k], provider=provider)
    result = agent.run("What auth method?")
    assert result.ok
    assert provider.call_count == 1   # exactly one LLM call
    assert_answer_contains(result, "oauth2")
```

---

## Recipe 14: Prompt Registry A/B Test (20 lines)

Override any pattern's system prompt, compare outputs, and roll back instantly.

```python
from brain.patterns import registry, ReActAgent
from brain.providers import LocalEchoProvider

provider = LocalEchoProvider()

# Register an improved system prompt
registry.override("react.system", "v2", """
You are a ReAct agent specialised in security research.
Available tools: {tool_names}
Always check for CVEs and cite NIST references when found.
""")

# See what changed
print(registry.diff("react.system", "1.0", "v2"))

# Run with v2 active
registry.activate("react.system", "v2")
agent = ReActAgent(tools={"search": lambda q: f"[{q}]"}, provider=provider)
result_v2 = agent.run("Research OAuth2 security vulnerabilities")

# Roll back to v1
registry.activate("react.system", "1.0")
result_v1 = agent.run("Research OAuth2 security vulnerabilities")

print(f"v1 answer length: {len(result_v1.answer)}")
print(f"v2 answer length: {len(result_v2.answer)}")
```

---

## Recipe 15: Unified Agent (5 lines)

Let `Agent` auto-select the best pattern — no need to know which one.

```python
from brain.patterns import Agent

# Auto-selects ReActAgent (has tools)
result = Agent(tools={"search": lambda q: f"[{q}]"}).run("Latest AI safety research")

# Auto-selects RAGAgent (has retriever)
corpus = ["The API uses OAuth2.", "Rate limit: 100 req/min."]
result = Agent(retriever=lambda q, k=3: corpus[:k]).run("What auth is used?")

# Auto-selects PlanAndExecuteAgent (task contains "research")
result = Agent().run("Research and summarise the history of the transformer architecture")

print(result.answer)
print(f"Pattern used: {result.metadata.get('pattern', 'auto')}")
```

---

## Running the Cookbook

```bash
# Run any recipe offline
python -c "exec(open('docs/cookbook.md').read())"  # won't work — copy snippets

# Or use the example scripts
python examples/patterns/01_react_agent.py
python examples/patterns/05_rag_agent.py

# No API key needed for any example above
```

## Going Further

- `/opt/SecondBrain/brain/patterns/README.md` — full patterns API reference
- [`examples/patterns/`](https://github.com/contextosai/SecondBrain/tree/main/examples/patterns) — runnable examples
- [`docs/components/patterns/overview.md`](../../components/patterns/overview.md) — current pattern overview and selection guide
- [`docs/components/antahkarana/overview.md`](../../components/antahkarana/overview.md) — cognitive architecture deep-dive
