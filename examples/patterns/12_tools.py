"""ToolSpec and @tool decorator — typed, self-documenting tools.

Demonstrates:
1. @tool decorator — infer schema from type hints
2. ToolSpec direct construction
3. Exporting to OpenAI / Anthropic function-calling format
4. tools_to_dict() — drop-in for {name: callable} agent dicts
5. tools_to_openai_schemas() — bulk schema export for LLM APIs

All examples work offline with LocalEchoProvider (no API key needed).

Run with:
    python examples/patterns/12_tools.py
"""

from __future__ import annotations

import json

from brain.patterns import (
    ReActAgent,
    ToolSpec,
    tool,
    tools_to_dict,
    tools_to_openai_schemas,
)
from brain.providers import LocalEchoProvider

provider = LocalEchoProvider()


# ---------------------------------------------------------------------------
# 1. @tool decorator — automatic schema inference
# ---------------------------------------------------------------------------


@tool("Search the web for current information about a topic")
def search(query: str) -> str:
    return f"[Search results for '{query}': top-3 relevant pages]"


@tool("Fetch the content of a web page")
def fetch_page(url: str, max_chars: int = 2000) -> str:
    return f"[Page content from {url}: {max_chars} chars]"


@tool(
    "Look up a value in the knowledge base",
    parameters={
        "type": "object",
        "properties": {
            "key": {"type": "string", "description": "The lookup key"},
            "namespace": {
                "type": "string",
                "description": "Optional namespace",
                "default": "global",
            },
        },
        "required": ["key"],
    },
)
def kb_lookup(key: str, namespace: str = "global") -> str:
    return f"[KB({namespace}): {key} → some value]"


def demo_decorator():
    print("=" * 60)
    print("1. @tool decorator")
    print("=" * 60)

    print(f"  search.name        = {search.name!r}")
    print(f"  search.description = {search.description!r}")
    print(f"  search.parameters  = {search.parameters}")
    print(f"  search('RAG')      = {search('RAG')}")
    print()

    print(f"  fetch_page params  = {fetch_page.parameters}")
    print()

    print(f"  kb_lookup params   = {kb_lookup.parameters}")
    print()


# ---------------------------------------------------------------------------
# 2. ToolSpec direct construction
# ---------------------------------------------------------------------------


def demo_toolspec_direct():
    print("=" * 60)
    print("2. ToolSpec direct construction")
    print("=" * 60)

    calculator = ToolSpec(
        name="calculator",
        fn=lambda expr: str(eval(expr, {"__builtins__": {}}, {})),  # noqa: S307
        description="Evaluate a simple arithmetic expression",
        parameters={
            "type": "object",
            "properties": {"expr": {"type": "string", "description": "e.g. '2 + 2'"}},
            "required": ["expr"],
        },
    )

    print(f"  calculator('2 + 2') = {calculator('2 + 2')}")
    print(f"  calculator('10 * 7') = {calculator('10 * 7')}")
    print()


# ---------------------------------------------------------------------------
# 3. Schema exports
# ---------------------------------------------------------------------------


def demo_schema_export():
    print("=" * 60)
    print("3. Schema exports (OpenAI / Anthropic)")
    print("=" * 60)

    openai_schema = search.to_openai_schema()
    print("  OpenAI schema:")
    print(f"    {json.dumps(openai_schema, indent=4)[:300]}")
    print()

    anthropic_schema = search.to_anthropic_schema()
    print("  Anthropic schema:")
    print(f"    name={anthropic_schema['name']!r}")
    print(f"    input_schema={anthropic_schema['input_schema']}")
    print()


# ---------------------------------------------------------------------------
# 4. tools_to_dict() — plug directly into any agent
# ---------------------------------------------------------------------------


def demo_tools_to_dict():
    print("=" * 60)
    print("4. tools_to_dict() — ToolSpecs as drop-in agent tools")
    print("=" * 60)

    tool_specs = [search, fetch_page, kb_lookup]
    tools_dict = tools_to_dict(tool_specs)

    print(f"  Tool names: {list(tools_dict.keys())}")

    # Use with any pattern
    agent = ReActAgent(tools=tools_dict, provider=provider, max_steps=4)
    result = agent.run("Find information about transformer architectures")
    print(f"  ok={result.ok}  iterations={result.iterations}")
    print(f"  Answer: {result.answer[:100]}")
    print()


# ---------------------------------------------------------------------------
# 5. Bulk schema export for a provider payload
# ---------------------------------------------------------------------------


def demo_bulk_schemas():
    print("=" * 60)
    print("5. tools_to_openai_schemas() — bulk export")
    print("=" * 60)

    schemas = tools_to_openai_schemas([search, fetch_page, kb_lookup])
    print(f"  Exported {len(schemas)} tool schemas")
    for s in schemas:
        fn = s["function"]
        req = fn["parameters"].get("required", [])
        print(f"    {fn['name']:20} required={req}")

    # Provider adapters can pass these schemas through to their tool-call format.
    print()
    print("  Usage: provider request payload includes tools=schemas")
    print()


if __name__ == "__main__":
    demo_decorator()
    demo_toolspec_direct()
    demo_schema_export()
    demo_tools_to_dict()
    demo_bulk_schemas()
    print("[ok] Tools demo complete.")
