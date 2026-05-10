# Prompt Store

SecondBrain now treats prompts as source-controlled assets instead of scattered inline strings.

## Why it exists

- Centralized prompt definitions are easier to diff, audit, and test.
- Typed variables make prompt rendering deterministic and safer.
- Versioned prompt IDs make migrations explicit.
- Prompt metadata can now flow into traces and event logs.

## Default renderer: minimal

The default prompt engine is `minimal`, not Jinja2.

Supported by default:
- `{{variable}}` substitution
- strict missing-variable detection
- explicit includes via the spec `includes:` field
- deterministic whitespace normalization

Not supported by default:
- loops
- macros
- arbitrary expressions
- function calls
- Python evaluation

This keeps prompt logic in Python orchestration code, where it is reviewable and testable.

## Optional renderer: Jinja2

Jinja2 is available only when a prompt spec explicitly sets:

```yaml
engine: jinja2
```

Rules:
- use it rarely
- treat it as advanced
- do not use it as a silent fallback
- keep prompt logic shallow even when enabled

The backend uses strict undefined handling and a sandboxed environment with no exposed globals or custom filters.

## Layout

```text
brain/prompts/
  models.py
  store.py
  loader.py
  registry.py
  renderer.py
  backends/
  compatibility.py
  specs/
```

Bundled prompt specs live under `brain/prompts/specs/`.
Local overrides still load from `vault/_prompts` or `SB_PROMPTS_DIR`.

## Prompt spec format

```yaml
id: planner.llm.user
version: "1.0.0"
status: active
kind: text
engine: minimal
description: Planner input template
tags: [production, planner]
judges:
  - prompt: evaluator.response_relevance
    when_inputs_present: [request_text, response_text, rendered_prompt_text, callsite]
variables:
  - name: goal
    type: str
    required: true
text: |
  Goal: {{goal}}
```

Core fields:
- `id`
- `version`
- `status`
- `kind`
- `engine`
- `description`
- `tags`
- `variables`
- `defaults`
- `judges`
- `text` or `messages`
- `includes`
- `metadata`
- `output_schema_ref`

Judge bindings:
- live in the generation prompt YAML rather than code
- reference another prompt spec, which must resolve to `kind: grader`
- declare `when_inputs_present` using runtime judge inputs such as `request_text`, `response_text`, `context_text`, `rendered_prompt_text`, `callsite`, `session_id`, and `trace_id`

## Adding a prompt

1. Add a YAML spec under `brain/prompts/specs/...`.
2. Default to `engine: minimal`.
3. Declare variables explicitly.
4. Add tests for loading and rendering.
5. Migrate callsites to `PromptStore.render(...)` where practical.

## Versioning and deprecation

- Keep a stable logical prompt ID.
- Add a new spec file for a new version.
- Pin callers to a version only when necessary.
- Mark old prompts as `deprecated` and set `deprecation_message`.

## CLI

Useful commands:

```bash
sb prompts list
sb prompts show planner.llm.system
sb prompts render planner.llm.user --vars '{"goal":"Ship tests","available_tool_ids_json":"[]"}'
sb prompts validate
sb prompts grep "task decomposition"
sb prompts find-legacy
```

## Guardrails and anti-patterns

Avoid:
- giant inline triple-quoted prompts near `provider.generate(...)`
- hidden prompt assembly in random helpers
- duplicated safety blocks across files
- using Jinja2 as the default renderer

Use `sb prompts find-legacy` and the prompt compatibility tests to catch new prompt scattering early.

## Migration guidance

Migrate in slices:
- move the prompt text into a spec
- add variables
- route rendering through `PromptStore`
- attach prompt metadata to traces/events
- leave a compatibility shim for remaining inline callers until they are converted
