# SecondBrain — Agent Instructions

You are operating inside the SecondBrain repo (clone it anywhere; commands assume the
repo root as cwd).

## Start here

- Read `docs/INDEX.md` before diving into the docs tree. It is the routing table
  for active documentation.
- If you add, remove, or rename docs, regenerate the index with
  `sb codebase docs-index --write`.
- For contributor workflow and quality expectations, prefer:
  - `docs/contributor/quickstart.md`
  - `docs/testing_strategy.md`

## Behavior contract

Agent instructions in this repo are failure-mode guardrails, not a preference
dump. When changing `AGENTS.md`, `CLAUDE.md`, or agent prompts, keep each rule
short, enforceable, and tied to a concrete mistake it prevents.

- Read nearby code, tests, and routed docs before writing; do not invent APIs,
  file paths, or conventions.
- Keep changes surgical. Do not refactor, rename, reformat, or "clean up"
  adjacent code unless the task requires it.
- Surface conflicting patterns instead of blending them. If two local
  conventions disagree, say which options exist and follow the narrower owner.
- Keep deterministic policy in code, not in model judgment. Routing, retries,
  thresholds, budgets, and safety gates should be explicit and testable.
- For multi-step work, checkpoint after meaningful steps with what changed, what
  remains, and what verification says.
- Tests must assert behavior and intent, not just exercise code paths or make
  coverage pass.
- Fail visibly. Report skipped work, partial success, unrun checks, swallowed
  errors, and assumptions that materially affect the result.
- Convention beats novelty in established code. Prefer the existing local
  pattern even when a different pattern looks cleaner in isolation.

## Repo map

- `brain/` is the Python package. The top-level `sb` CLI is assembled in
  `brain/cli/`; shared runtime primitives live in `brain/kernel/`,
  `brain/runtime/`, `brain/agent/`, and `brain/chat/`.
- `brain/serve/` is the local FastAPI daemon and browser-UI backend.
- `serve-ui/` is the Vite/React operator UI. Build output is served by
  `brain/serve/static/`.
- `mac/SecondBrainMac/` is the SwiftUI shell for the Mac app.
- `tests/` mirrors feature areas. Prefer adding focused tests near the behavior
  being changed instead of expanding broad smoke files.
- `contracts/`, `ops/`, `templates/`, `examples/`, and `demo_vault/` are
  committed fixtures, schemas, examples, and local-first demo material.
- `.secondbrain/`, `.smart-env/`, `vault/`, `backups/`, `out/`, `logs/`,
  `site/`, caches, and `*.egg-info/` are local/generated state unless a task
  explicitly says to inspect or preserve their contents.

## Default workflow

- Start with `git status` and keep your diff tightly scoped.
- Use the project virtualenv for Python commands. Activate it with
  `source .venv/bin/activate`, or call `.venv/bin/python` directly when running
  commands like `python -m pytest -q`; the bare `python` executable may not be
  available on every local shell.
- Prefer `rg` for codebase search and targeted reads over broad scanning.
- Make small, reviewable changes unless the task explicitly requires a wider refactor.
- Keep owned source files under 600 lines where practical. When a file grows
  past that ceiling, split it around stable ownership boundaries before adding
  more behavior; generated, vendored, fixture, and asset files are exempt.
- Work with existing local changes, not against them. Do not overwrite or revert
  unrelated edits you did not make.
- Treat `sb` as the primary CLI entrypoint once the repo is installed. Use
  `./scripts/sb` only when you specifically need the wrapper.
- Respect layer boundaries. If you change cross-layer imports, run
  `tools/check_layers.py` or `make lint`; the current rules live in
  `tools/layer_rules.toml`.
- For user-facing CLI changes, update relevant docs/help references and
  regenerate the committed UI schema with `sb ui-schema --write-default`.

## Quality gates

- Preferred full-project validation: `sb dev review`
- Useful narrower loops:
  - `ruff format --check .`
  - `ruff check .`
  - `pytest -q`
  - `mkdocs build`
  - `sb --help`
  - `sb chat --help`
  - `sb workflow --help`
- Python target loops are available through `make test-*` targets such as
  `make test-chat`, `make test-agent`, `make test-mcp`, `make test-workflow`,
  and `make test-infra`.
- Frontend loop for `serve-ui/` changes:
  - `npm run test`
  - `npm run build`
- Mac app loop for `mac/SecondBrainMac/` changes:
  - `scripts/ui/build_mac.sh`
  - `xcodebuild -project mac/SecondBrainMac/SecondBrainMac.xcodeproj -scheme SecondBrainMac -configuration Debug test`
- If you change docs, run `mkdocs build` and refresh any affected CLI help text.
- If you add or change tests that touch shared state, thread-heavy runtimes, or
  embedding/retrieval startup, prefer serial execution with `pytest -n 0` for
  that slice. The default repo config uses `pytest -n auto`.
- Provider, connector, embedding, and optional integration tests should remain
  offline-safe by default. Stub live services unless the task explicitly asks for
  Ollama, n8n, Dify, Gmail, Slack, Apple data, or another external integration.
- Do not claim success without running relevant verification locally. If you
  could not run something, say so explicitly.
- Before committing or pushing Python changes, run both `ruff format --check .`
  and `ruff check .`; `ruff check .` alone does not catch formatter drift.

## Definition of done

- Behavior changes include tests under `tests/` at the right level
  (unit/contract/integration).
- Relevant lint, test, and smoke checks pass locally.
- Docs and help text are updated for any user-visible behavior or CLI changes.
- CLI surface changes keep `brain/ui_schema/cli_schema.json` in sync.
- Final handoff includes a concise changelog-style summary and the reason for the
  change.

## Chat / SSE stream contract

When adding a new event type to the chat pipeline, update all of these in the
same diff:

1. `brain/serve/chat_runtime.py`
   Add `on_<event>` to `QueueCallbacks` and add the event type string to
   `STREAM_EVENT_TYPES`.
2. `brain/serve/routers/core.py`
   No code change is usually required. `GET /stream-events` serves
   `STREAM_EVENT_TYPES`.
3. `serve-ui/src/lib/chat.ts`
   Handle the event in `reduceStreamEvent` and add the type to
   `HANDLED_EVENT_TYPES`.
4. `serve-ui/src/pages/ChatPage.tsx`
   Render the new state in the thread UI.

Startup drift check:

- The web UI fetches `/stream-events` on load.
- If the server emits a type not handled by `reduceStreamEvent`, the browser logs
  a `console.warn`.
- After adding an event, check the browser DevTools console for drift warnings.

## Safety and permissions

- Never run destructive commands such as `rm -rf`, force pushes, branch resets,
  or database deletion without explicit instruction.
- Avoid network access unless the task requires it.
- Avoid new heavyweight dependencies unless the improvement clearly justifies
  them.
- Preserve a working tree the user can continue from.
