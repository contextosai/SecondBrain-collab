# RAG Agent

`RAGAgent` (Lewis et al., 2020) retrieves relevant chunks before generating an answer, grounding the response in supplied documents rather than parametric memory alone.

## Usage

```python
from brain.patterns import RAGAgent

# Simple keyword retriever
corpus = ["The API uses OAuth2.", "Rate limit: 100 req/min."]
retriever = lambda q, k=3: corpus[:k]

agent = RAGAgent(retriever=retriever, top_k=5, include_sources=True)
result = agent.run("What auth method does the API use?")
print(result.answer)
print(result.metadata["sources"])  # retrieved chunks
```

## API Reference

::: brain.patterns.rag.RAGAgent
    options:
      show_source: true
      members:
        - __init__
        - run

## Retriever Contract

```python
Retriever = Callable[[str, int], list[str]]
#                     query  top_k   chunks
```

The retriever receives the task string and `top_k`; it must return a list of text strings.

## SecondBrain VectorStore

Plug in the built-in vector store for vault-grounded answers:

```python
from brain.state import VectorStore
from brain.config import get_settings

settings = get_settings()
vs = VectorStore(settings.paths.chroma_dir, model_name=settings.retrieval.embedding_model)

agent = RAGAgent(
    retriever=lambda q, k=5: [c.text for c in vs.search(q, top_k=k)],
)
```

## When to Use

| Situation | Recommendation |
|---|---|
| Answer must cite specific documents | RAGAgent |
| Knowledge base is local / private | RAGAgent |
| Open-ended web research | ReAct + search tool |
| Self-improving critique loop | Reflexion |
