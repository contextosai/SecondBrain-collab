# Tool Specs

`ToolSpec` and the `@tool` decorator wrap plain Python functions with typed metadata — name, description, and a JSON-schema parameter definition. Agents accept `ToolSpec` objects exactly like raw callables, and you can export them to provider tool-schema formats with one call.

## Quick start

```python
from brain.patterns import tool, ReActAgent
from brain.providers import LocalEchoProvider

@tool("Search local notes for relevant information")
def search(query: str) -> str:
    return f"[results: {query}]"

# Drop straight into any agent — no changes needed
agent = ReActAgent(tools={"search": search}, provider=LocalEchoProvider())
result = agent.run("Summarize the AI safety notes")
```

## @tool decorator

```python
from brain.patterns import tool

# Minimal — infers parameter schema from type hints
PAGES = {
    "local://handbook": "SecondBrain tools should be offline-safe by default.",
}

@tool("Fetch the contents of a local fixture page")
def fetch_page(url: str, max_chars: int = 2000) -> str:
    return PAGES.get(url, "Not found")[:max_chars]

# Override with a hand-crafted schema
@tool("Execute a database query", parameters={
    "type": "object",
    "properties": {
        "sql": {"type": "string", "description": "SQL SELECT statement"},
        "limit": {"type": "integer", "description": "Row limit", "default": 100},
    },
    "required": ["sql"],
})
def run_query(sql: str, limit: int = 100) -> str:
    return db.execute(sql, limit=limit)

# Custom name
@tool("Internal alias", name="my_tool")
def my_function(x: str) -> str:
    return x
```

Type-hint → JSON-schema mapping:

| Python type | JSON schema type |
|-------------|-----------------|
| `str` | `"string"` |
| `int` | `"integer"` |
| `float` | `"number"` |
| `bool` | `"boolean"` |
| `list` | `"array"` |
| `dict` | `"object"` |
| *(no hint)* | `"string"` |

## Schema export

```python
# Provider function-calling format
schema = search.to_openai_schema()
# {
#   "type": "function",
#   "function": {
#     "name": "search",
#     "description": "Search the web for current information",
#     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
#   }
# }

# Anthropic-compatible tool-use format
schema = search.to_anthropic_schema()
# {"name": "search", "description": "...", "input_schema": {...}}
```

## Bulk helpers

```python
from brain.patterns import tools_to_dict, tools_to_openai_schemas

specs = [search, fetch_page, run_query]

# Convert to {name: callable} dict for agents
tools_dict = tools_to_dict(specs)
agent = ReActAgent(tools=tools_dict)

# Export all schemas for a provider payload
schemas = tools_to_openai_schemas(specs)
assert schemas[0]["type"] == "function"
```

## ToolSpec direct construction

```python
from brain.patterns import ToolSpec

calculator = ToolSpec(
    name="calculator",
    fn=lambda expr: str(eval(expr)),
    description="Evaluate arithmetic expressions",
    parameters={
        "type": "object",
        "properties": {"expr": {"type": "string"}},
        "required": ["expr"],
    },
)

print(calculator("2 + 2"))           # "4"
print(calculator.to_openai_schema()) # {...}
```

## Full example: ReAct with typed tools

```python
from pathlib import Path

from brain.patterns import ReActAgent, tool, tools_to_dict
from brain.providers import LocalEchoProvider

@tool("Search local notes")
def local_search(query: str) -> str:
    notes = {
        "transformer": "Transformer architectures use attention over token sequences.",
        "rag": "RAG combines retrieval with generation.",
    }
    return notes.get(query.lower(), "Not found")

@tool("Read a file from the filesystem")
def read_file(path: str) -> str:
    return Path(path).read_text()

@tool("Look up a fact in the knowledge base")
def kb_lookup(topic: str, namespace: str = "global") -> str:
    return knowledge_base.get(namespace, {}).get(topic, "Not found")

agent = ReActAgent(
    tools=tools_to_dict([local_search, read_file, kb_lookup]),
    provider=LocalEchoProvider(),
)
result = agent.run("Summarize transformer architecture notes")
print(result.answer)
```

## API Reference

::: brain.patterns.tools.ToolSpec
    options:
      members: [__init__, __call__, to_openai_schema, to_anthropic_schema, to_dict]

::: brain.patterns.tools.tool

::: brain.patterns.tools.tools_to_dict

::: brain.patterns.tools.tools_to_openai_schemas
