# SecondBrain — Agent Instructions

You are operating inside the SecondBrain repo. Treat this file as a routing
table plus failure-mode guardrails; durable workflow detail belongs in docs.

## Start Here

- Read `docs/INDEX.md` before diving into the docs tree.
- For contributor workflow and quality expectations, prefer:
  - `docs/contributor/quickstart.md`
  - `docs/contributor/agent-operability.md`
  - `docs/contributor/testing-strategy.md`
- If you add, remove, or rename docs, regenerate the index with
  `sb codebase docs-index --write`.

## Behavior Contract

- Read nearby code, tests, and routed docs before writing; do not invent APIs,
  paths, or conventions.
- Keep changes surgical unless the task explicitly requires a wider refactor.
- Surface conflicting local patterns instead of blending them.
- Keep deterministic policy in code, not model judgment. Routing, retries,
  thresholds, budgets, and safety gates should be explicit and testable.
- Checkpoint multi-step work with what changed, what remains, and what
  verification says.
- Tests must assert behavior and intent, not just exercise code paths.
- Fail visibly. Report skipped work, partial success, unrun checks, swallowed
  errors, and assumptions that materially affect the result.
- Convention beats novelty in established code.

## Repo Map

- `brain/` is the Python package. CLI assembly lives in `brain/cli/`; shared
  runtime primitives live in `brain/kernel/`, `brain/runtime/`, `brain/agent/`,
  and `brain/chat/`.
- `brain/serve/` is the local FastAPI daemon and browser-UI backend.
- `serve-ui/` is the Vite/React operator UI. Build output is served by
  `brain/serve/static/`.
- `mac/SecondBrainMac/` is the SwiftUI shell for the Mac app.
- `tests/` mirrors feature areas. Prefer focused tests near changed behavior.
- `contracts/`, `ops/`, `templates/`, `examples/`, and `demo_vault/` are
  committed fixtures, schemas, examples, and local-first demo material.
- `.secondbrain/`, `.smart-env/`, `vault/`, `backups/`, `out/`, `logs/`,
  `site/`, caches, and `*.egg-info/` are local/generated state unless a task
  explicitly says to inspect or preserve them.

## Default workflow

- Start with `git status` and keep your diff tightly scoped.
- Use the project virtualenv: `source .venv/bin/activate`, or call
  `.venv/bin/python` directly.
- Prefer `rg` for search and targeted reads over broad scanning.
- Keep owned source files under 600 lines where practical; split growing files
  around stable ownership boundaries.
- Work with existing local changes. Do not overwrite or revert unrelated edits.
- Treat `sb` as the primary CLI entrypoint once the repo is installed.
- Respect layer boundaries. If changing cross-layer imports, run
  `tools/check_layers.py` or `make lint`; rules live in `tools/layer_rules.toml`.
- For user-facing CLI changes, update docs/help references and regenerate
  `brain/ui_schema/cli_schema.json` with `sb ui-schema --write-default`.

## Quality Gates

- Preferred full-project validation: `sb dev review`.
- Useful narrower loops: `ruff format --check .`, `ruff check .`, `pytest -q`,
  `mkdocs build`, `sb --help`, `sb chat --help`, `sb workflow --help`.
- Python target loops are available through `make test-*` targets such as
  `make test-chat`, `make test-agent`, `make test-mcp`, `make test-workflow`,
  and `make test-infra`.
- Frontend loop for `serve-ui/`: `npm run test` and `npm run build`.
- Mac app loop: `scripts/ui/build_mac.sh`, then
  `xcodebuild -project mac/SecondBrainMac/SecondBrainMac.xcodeproj -scheme SecondBrainMac -configuration Debug test`.
- If you change docs, run `mkdocs build` and refresh affected generated help.
- For tests that touch shared state, thread-heavy runtimes, or
  embedding/retrieval startup, prefer serial execution with `pytest -n 0`.
- Provider, connector, embedding, and optional integration tests must remain
  offline-safe by default unless the task explicitly asks for a live service.
- Before committing Python changes, run both `ruff format --check .` and
  `ruff check .`.

## Definition Of Done

- Behavior changes include focused tests under `tests/`.
- Relevant lint, test, and smoke checks pass locally.
- Docs/help text are updated for user-visible behavior.
- CLI surface changes keep `brain/ui_schema/cli_schema.json` in sync.
- Final handoff includes a concise changelog-style summary and the reason for
  the change.

## Stream Contract

When adding a chat stream event, keep the backend event list, `/stream-events`,
the UI reducer, and the Chat page rendering in lock-step. The detailed contract
lives in `docs/contributor/agent-operability.md` and
`docs/reference/agent-harness-frontend-contract.md`.

## Safety And Permissions

- Never run destructive commands such as `rm -rf`, force pushes, branch resets,
  or database deletion without explicit instruction.
- Avoid network access unless the task requires it.
- Avoid new heavyweight dependencies unless the improvement clearly justifies
  them.
- Preserve a working tree the user can continue from.
