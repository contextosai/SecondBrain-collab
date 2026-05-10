# Prompt Registry

`brain.patterns.prompts` ships a versioned, centralized registry of all pattern prompts. Override any system prompt without touching pattern source code, A/B test prompt versions, and diff changes with a unified view.

## Why a prompt registry?

| Without registry | With registry |
|-----------------|--------------|
| Prompts hardcoded in pattern files | Prompts in a single queryable registry |
| Override requires forking | Override in one line: `registry.override(...)` |
| No version history | Full version history with diff support |
| No A/B testing path | Activate any registered version on demand |
| Prompts not inspectable at runtime | `registry.list()`, `registry.render()` |

## Quick start

```python
from brain.patterns import registry, render

# See all registered prompts
for entry in registry.list():
    print(f"{entry.name:30} v{entry.active_version}")

# Render the active ReAct system prompt
text = render("react.system", tool_names="search, fetch_page")
print(text)

# Override for your use case
registry.override("react.system", "security-v1", """
You are a ReAct security research agent.
Available tools: {tool_names}
Always check for CVEs and cite NIST references when available.
""")

# Diff what changed
print(registry.diff("react.system", "1.0", "security-v1"))

# Roll back instantly
registry.activate("react.system", "1.0")
```

## Built-in prompts

All pattern prompts are registered at import time:

| Name | Tags | Placeholders |
|------|------|--------------|
| `react.system` | react, system | `tool_names` |
| `react.user` | react, user | `task` |
| `plan_execute.plan` | plan_execute, planning | `task`, `max_steps` |
| `plan_execute.execute` | plan_execute, execution | `task`, `step`, `step_num`, `total_steps`, `previous_results` |
| `reflexion.generate` | reflexion, generate | `task` |
| `reflexion.critique` | reflexion, critique | `task`, `answer` |
| `reflexion.refine` | reflexion, refine | `task`, `answer`, `critique` |
| `rag.generate` | rag, generate | `task`, `context` |
| `multi_agent.synthesize` | multi_agent, synthesize | `task`, `sub_results`, `n_agents` |
| `hitl.resume` | hitl, resume | `task`, `tool_name`, `reason` |

## @prompt decorator

Register prompts declaratively:

```python
from brain.patterns import prompt, registry

@prompt("my_agent.system", version="1.0", tags=["my_agent"])
def _():
    return """
    You are a specialist agent for {domain}.
    Tools: {tool_names}
    Always respond in {language}.
    """

# Render it
text = registry.render("my_agent.system",
    domain="security", tool_names="nmap, shodan", language="English")
```

## Version management

```python
from brain.patterns import registry

# Register v2 without activating it
registry.register("react.system", "2.0",
    "v2 prompt with {tool_names}",
    activate=False)

# Inspect all versions
print(registry.versions("react.system"))  # ["1.0", "2.0"]

# Activate v2
registry.activate("react.system", "2.0")

# Activate v1 (rollback)
registry.activate("react.system", "1.0")
```

## Template placeholders

```python
pt = registry.get("rag.generate")
print(pt.placeholders())  # ["context", "task"]
print(pt.render(task="What is X?", context="X is ..."))
```

Missing placeholders are left as `{placeholder}` rather than raising — so partial renders work:

```python
text = pt.render(task="What is X?")
# context placeholder left as-is: "Context:\n{context}\n\nQuestion: What is X?"
```

## Diff between versions

```python
diff = registry.diff("react.system", "1.0", "2.0")
# Returns unified diff string:
# --- react.system@1.0
# +++ react.system@2.0
# @@ ...
```

## A/B testing pattern

```python
from brain.patterns import registry, ReActAgent
from brain.providers import LocalEchoProvider

provider = LocalEchoProvider()

def run_with_version(version: str, task: str) -> str:
    registry.activate("react.system", version)
    agent = ReActAgent(tools={"search": lambda q: f"[{q}]"}, provider=provider)
    return agent.run(task).answer

# Run both versions on the same task
result_v1 = run_with_version("1.0", "Explain RAG")
result_v2 = run_with_version("2.0", "Explain RAG")

# Compare quality metrics
print(f"v1 length: {len(result_v1)}, v2 length: {len(result_v2)}")
```

## API Reference

::: brain.patterns.prompts.PromptTemplate
    options:
      members: [__init__, render, diff, placeholders]

::: brain.patterns.prompts.PromptRegistry
    options:
      members:
        - register
        - override
        - get
        - render
        - activate
        - list
        - versions
        - diff
        - names

::: brain.patterns.prompts.prompt
::: brain.patterns.prompts.render
