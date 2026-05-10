# Conversation Memory

`ConversationMemory` gives any pattern a persistent, searchable short-term memory. Add past interactions, retrieve recent history, keyword-search for relevant context, and compose with retrieval pipelines.

## Quick start

```python
from brain.patterns import ConversationMemory, ReActAgent

memory = ConversationMemory(max_recent=50)
agent = ReActAgent(tools={"search": my_search})

# Turn 1
result = agent.run("What is OAuth2?")
memory.add(task="What is OAuth2?", answer=result.answer)

# Turn 2 — inject relevant memory into the prompt
context = memory.search("authentication token", top_k=1)
task = f"Context: {context[0]}\n\nQuestion: What token format is used?"
result2 = agent.run(task)
memory.add(task=task, answer=result2.answer)
```

## SQLite persistence

Omit `db_path` for in-memory only; pass a path to persist across sessions:

```python
from pathlib import Path
from brain.patterns import ConversationMemory

# Writes to disk — survives process restarts
memory = ConversationMemory(
    db_path=Path("~/.secondbrain/memory.db").expanduser(),
    max_recent=200,
)
```

## Keyword search

```python
memory.add("OAuth2 question", "OAuth2 is an authorization framework.")
memory.add("JWT question", "JWT tokens carry signed claims.")
memory.add("RAG question", "RAG combines retrieval with generation.")

results = memory.search("token authentication", top_k=2)
# → ["OAuth2 is an authorization...", "JWT tokens carry..."]
```

Search ranks entries by term overlap between the query and stored `task + answer` text. No embeddings required.

## as_retriever() — compose with RAGAgent

Mix memory chunks with a corpus retriever:

```python
from brain.patterns import RAGAgent, ConversationMemory

memory = ConversationMemory()
memory.add("auth question", "OAuth2 is used for all API calls.")

def corpus_retriever(query: str, top_k: int = 3) -> list[str]:
    return ["The API uses OAuth2.", "Rate limit: 100 req/min."][:top_k]

# memory_weight controls the fraction of top_k slots filled from memory
hybrid = memory.as_retriever(corpus_retriever, memory_weight=0.4)

agent = RAGAgent(retriever=hybrid, top_k=5)
result = agent.run("What auth method is used?")
```

With `memory_weight=0.4` and `top_k=5`, up to 2 slots come from memory and 3 from the corpus.

## Multi-turn conversation loop

```python
from brain.patterns import ReActAgent, ConversationMemory

memory = ConversationMemory(max_recent=20)
agent = ReActAgent(tools={"search": my_search})

for user_message in conversation_stream:
    # Retrieve relevant past context
    past = memory.search(user_message, top_k=1)
    context = f"Conversation history:\n{past[0]}\n\n" if past else ""
    result = agent.run(f"{context}{user_message}")
    memory.add(task=user_message, answer=result.answer)
    print(result.answer)
```

## API Reference

::: brain.patterns.memory.ConversationMemory
    options:
      members: [__init__, add, recent, search, as_retriever]

::: brain.patterns.memory.MemoryEntry

## Sync vs Async

`ConversationMemory` is sync. For async pipelines, call `memory.search()` and `memory.add()` in a thread executor:

```python
import asyncio
from brain.patterns import ConversationMemory

memory = ConversationMemory()

async def async_search(query: str) -> list[str]:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, memory.search, query, 3)
```
