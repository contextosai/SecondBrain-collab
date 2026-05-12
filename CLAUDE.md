# SecondBrain Claude Code Guide

You are working in the SecondBrain repo. Commands assume the repo root as cwd.
SecondBrain is a local-first runtime for grounded retrieval, durable memory,
context packs, governed tools, automations, and agent workflows.

This file is a behavior contract. Keep it compact: add rules only when they
prevent a concrete failure seen in this repo. Prefer routing to current docs and
CLI help over copying large command inventories here.

## Start Here

- Read `AGENTS.md`, then `docs/INDEX.md`, then the routed doc for the subsystem
  you are touching.
- Start every code task with `git status`.
- Use `.venv/bin/python` for Python commands; bare `python` may be unavailable.
- Treat `sb` as the primary CLI entrypoint once installed. Use `./scripts/sb`
  only when the wrapper is specifically needed.
- Trust `sb --help`, current code, and tests before stale docs.

## Behavior Rules

- Read nearby code, tests, and docs before writing. Do not invent APIs, imports,
  file paths, settings, or conventions.
- Keep edits surgical. Do not refactor, rename, reformat, or clean up adjacent
  code unless it is required for the task.
- Surface conflicting local patterns instead of blending them. Follow the
  narrower owner when ownership is clear; otherwise ask.
- Keep deterministic decisions in deterministic code. Retry rules, routing,
  escalation thresholds, token budgets, and safety gates must be explicit and
  testable.
- Match established local convention even when a newer pattern looks cleaner in
  isolation.
- For multi-step work, checkpoint after meaningful steps with what changed, what
  remains, and what verification says.
- Tests must verify behavior and intent, not just make code execute.
- Fail visibly. Report skipped work, partial success, swallowed errors, unrun
  checks, and assumptions that affect correctness.

## Repo Map

- `brain/`: Python package and `sb` CLI assembly.
- `brain/serve/`: FastAPI daemon and browser-UI backend.
- `serve-ui/`: Vite/React operator UI; build output is served by
  `brain/serve/static/`.
- `mac/SecondBrainMac/`: SwiftUI Mac shell.
- `tests/`: mirrors feature areas; add focused tests near changed behavior.
- `contracts/`, `ops/`, `templates/`, `examples/`, `demo_vault/`: committed
  schemas, fixtures, examples, and local-first demos.
- `.secondbrain/`, `.smart-env/`, `vault/`, `backups/`, `out/`, `logs/`,
  `site/`, caches, and `*.egg-info/`: local or generated state unless the task
  explicitly says otherwise.

## Common Commands

Use `sb --help` and `docs/reference/cli.md` for the full command surface. Common
loops:

```bash
sb --help
sb doctor
sb ask "<question>"
sb pack "<intent>"
sb context compile "<intent>" --json
sb memory search "<topic>" --json
sb open-loops
sb workflow --help
sb serve
sb codebase search "<q>"
```

Quality loops:

```bash
ruff format --check .
ruff check .
pytest -q
mkdocs build
sb --help
sb chat --help
sb workflow --help
```

Use narrower tests for small changes. For shared state, thread-heavy runtimes,
memory, retrieval, or embedding startup, prefer serial execution with
`pytest -n 0` for that slice.

After adding or changing CLI commands:

```bash
.venv/bin/python -m brain.cli ui-schema --write-default
```

## Known Pre-Existing Failures

Do not investigate these unless the task explicitly targets them:

- `tests/test_flights_mcp.py`: requires an internal MCP server not available
  locally.
- `tests/test_travel_cognitive.py`: hotel MCP unavailable plus behavior drift
  from `b57bfcd`.
- `tests/test_e2e_smoke.py`: 240s subprocess timeout in this environment.

## Runtime Contracts

### Chat / SSE Events

When adding a chat stream event type, update all of these in the same diff:

1. `brain/serve/chat_runtime.py`: add `on_<event>` to `QueueCallbacks` and add
   the event string to `STREAM_EVENT_TYPES`.
2. `serve-ui/src/lib/chat.ts`: handle it in `reduceStreamEvent` and add it to
   `HANDLED_EVENT_TYPES`.
3. `serve-ui/src/pages/ChatPage.tsx`: render the new state in the thread UI.

`brain/serve/routers/core.py` usually needs no code change because
`GET /stream-events` serves `STREAM_EVENT_TYPES`.

### CLI Schema

User-facing CLI surface changes must keep `brain/ui_schema/cli_schema.json` in
sync via `sb ui-schema --write-default`.

### Layering

If you change cross-layer imports, run `tools/check_layers.py` or `make lint`.
Layer rules live in `tools/layer_rules.toml`.

## Memory And Vault

- Markdown is the durable user-facing format.
- Prefer `sb capture ...`, `sb ingest <path>`, or knowledge assimilation
  commands when content should enter retrieval, memory, or event logs.
- For source-aware ideas that may change behavior, use:

```bash
sb knowledge shravan add "..." --source design_note --title "..."
sb knowledge manan reflect <shravan_id>
sb knowledge nididhyasan implement <manan_id>
```

- `sb_ingest` and capture flows write to state, vault, and indexes. Use them
  only when adding content is intended.

## MCP And Hooks

Project Claude Code config lives at `.claude/settings.json` and registers the
`secondbrain` MCP server through `.venv/bin/python -m brain.mcp.cc_server`.
The server exposes recall, ask, ingest, pack, open-loop, decision, meeting,
grounded-answer, and autodata tools.

Active hooks:

- `SessionStart`: injects vault stats and MCP tool list.
- `PostToolUse` for Edit/Write: auto-ingests `.md` files under `vault/`.
- `PreToolUse` for Bash: blocks `rm -rf *`.

Hook scripts live in `brain/mcp/hooks/`.

## Safety

- Work with existing local changes. Never revert unrelated edits.
- Never delete user data, reset branches, force-push, or run destructive shell
  commands without explicit instruction.
- Email, calendar, messages, external posts, and other real-world side effects
  require explicit confirmation.
- Avoid network access and new heavyweight dependencies unless the task clearly
  requires them.
- Do not claim success without running relevant verification. If a check could
  not be run, say so.

## Test Baseline

No persistent failing tests are blessed here beyond the named pre-existing
failures. If a check fails, treat it as real until you can show it is unrelated
to your change with a targeted reproduction and clear evidence.
