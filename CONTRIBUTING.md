# Contributing to SecondBrain

This is the root contributor guide for setup, validation, documentation, and
pull requests. The detailed contributor docs live under `docs/contributor/`; use
this file as the starting checklist.

Start with:

- [docs/INDEX.md](docs/INDEX.md) for the active documentation routing table
- [docs/contributor/README.md](docs/contributor/README.md) for contributor doc order
- [docs/contributor/quickstart.md](docs/contributor/quickstart.md) for local setup
- [docs/testing_strategy.md](docs/testing_strategy.md) for test placement and scope
- [docs/contributor/component-test-entrypoints.md](docs/contributor/component-test-entrypoints.md)
  for narrow validation loops

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Local Setup](#2-local-setup)
3. [First-Run Readiness](#3-first-run-readiness)
4. [Development Workflow](#4-development-workflow)
5. [Validation Commands](#5-validation-commands)
6. [Environment Variables](#6-environment-variables)
7. [Project Layout](#7-project-layout)
8. [Documentation and CLI Changes](#8-documentation-and-cli-changes)
9. [Submitting a Pull Request](#9-submitting-a-pull-request)
10. [Commit Message Convention](#10-commit-message-convention)
11. [Known Default Skips](#11-known-default-skips)
12. [Security and Data Handling](#12-security-and-data-handling)

---

## 1. Prerequisites

| Requirement | Version | Notes |
|---|---:|---|
| Python | 3.12 / 3.13 | Pinned `>=3.12,<3.14` in `pyproject.toml` (3.14 wheel coverage gaps). CI uses 3.12. |
| pip | Recent | Used for editable installs. |
| git | Any maintained version | Required for normal contribution flow. |
| SQLite | 3.35+ | Bundled with current Python builds on most platforms. |
| Node.js | 20+ | Required only for `serve-ui/` work. |
| Xcode | Current macOS toolchain | Required only for `mac/SecondBrainMac/` work. |
| Docker | Optional | Needed only for the optional integration stack. |

Provider keys are optional. Most setup, docs, CLI discovery, unit tests, offline
demos, and `LocalEchoProvider` fallback flows work without live provider access.

| Variable | When needed |
|---|---|
| `OPENAI_API_KEY` | OpenAI-backed chat, agents, or synthesis |
| `ANTHROPIC_API_KEY` | Anthropic-backed chat, agents, or synthesis |
| `GOOGLE_API_KEY` | Gemini-backed chat, agents, or synthesis |
| `SB_OLLAMA_HOST` / `SB_OLLAMA_MODEL` | Local Ollama-backed inference |

---

## 2. Local Setup

The fastest first run is the repo-local quickstart:

```bash
git clone https://github.com/contextosai/SecondBrain-collab.git
cd SecondBrain-collab
make quickstart
```

That creates `.venv/`, writes portable config under `.secondbrain/config/`, uses
repo-local state under `.secondbrain/state/`, seeds `.secondbrain/demo_vault/`
from committed `demo_vault/` fixtures, runs the offline knowledge demo, and runs
the offline ReAct pattern example.

For day-to-day development, install dev dependencies after creating the
repo-local config:

```bash
make setup
make install
make doctor-local
```

Equivalent manual setup:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
pip install -e ".[dev]"
```

If `python3 --version` is outside `3.12 / 3.13`, create the virtualenv with a
supported binary, for example `python3.12 -m venv .venv`, or run
`make setup PYTHON_BIN=/path/to/python3.12`. The Makefile auto-detects
python3.12 or python3.13 on PATH and prefers them over plain `python3`
(which on Homebrew often resolves to 3.14).

Use `sb` as the primary CLI after installation:

```bash
source .venv/bin/activate
sb --help
```

Use `./scripts/sb` only when you specifically need the wrapper behavior.

---

## 3. First-Run Readiness

Use the maintained setup and doctor paths before manually creating config files:

```bash
make doctor-local
sb onboard --help
sb doctor --help
make help
```

For your own vault and normal operator defaults, run:

```bash
sb onboard
sb doctor
sb home
sb today
```

Useful offline smoke flow:

```bash
make demo-knowledge
python examples/patterns/01_react_agent.py
```

The repo-local setup deliberately avoids touching a contributor's personal
`~/.secondbrain` state while evaluating the checkout.

---

## 4. Development Workflow

- Start with `git status` and keep the diff focused.
- Prefer `rg` and targeted file reads over broad scanning.
- Work with unrelated local changes instead of reverting them.
- Follow existing package patterns and layer boundaries before adding new
  abstractions.
- Keep owned source files under 600 lines where practical; split around stable
  ownership boundaries when a file grows beyond that.
- Treat `sb` as the primary CLI once installed.
- Stub live providers, network services, and optional integrations in default
  tests unless the task explicitly requires a live service.
- For behavior changes, add focused tests near the feature area instead of
  expanding broad smoke files.

If a change crosses architectural layers, run:

```bash
python tools/check_layers.py
```

For agent-directed or larger implementation work, read
[docs/contributor/agent-operability.md](docs/contributor/agent-operability.md)
before widening scope.

---

## 5. Validation Commands

The preferred local pre-PR gate is:

```bash
sb dev review
```

`sb dev review` runs the deterministic review steps available in the current
environment: ruff format check, ruff lint, mypy when configured, and pytest.

CI currently runs the broader explicit gate:

```bash
python -m ruff format --check .
python -m ruff check .
python tools/check_layers.py
python -m brain.cli --help
python -m pytest -q
NO_MKDOCS_2_WARNING=true python -m mkdocs build
```

Before committing or pushing Python changes, run both formatter and linter
checks. `ruff check .` does not catch formatter drift:

```bash
python -m ruff format --check .
python -m ruff check .
```

Useful narrower loops:

```bash
make fmt
make lint
make test
make test-fast
make test-chat
make test-agent
make test-mcp
make test-workflow
make test-infra
```

Use
[docs/contributor/component-test-entrypoints.md](docs/contributor/component-test-entrypoints.md)
to choose the smallest component loop for the source area you changed.

When a slice touches shared state, embedding/retrieval startup, thread-heavy chat
runtimes, or other global resources, prefer serial execution for that slice:

```bash
.venv/bin/python -m pytest tests/chat -n 0 -q
```

Frontend validation for `serve-ui/` changes:

```bash
cd serve-ui
npm run test
npm run build
```

Mac shell validation for `mac/SecondBrainMac/` changes:

```bash
scripts/ui/build_mac.sh
xcodebuild -project mac/SecondBrainMac/SecondBrainMac.xcodeproj \
  -scheme SecondBrainMac \
  -configuration Debug \
  test
```

---

## 6. Environment Variables

Create a `.env` file at the project root only for local development. It is
gitignored. Add only the keys you actually need:

```dotenv
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...
GOOGLE_API_KEY=...

SB_CONFIG=/path/to/config.yaml
SB_STATE_DIR=/path/to/state
SB_VAULT_DIR=/path/to/vault

SB_OLLAMA_HOST=http://localhost:11434
SB_OLLAMA_MODEL=qwen3.5:9b
```

SecondBrain is functional without provider keys for setup, doctor, local command
discovery, many tests, the offline demo, and `LocalEchoProvider` fallback flows.

If an older personal config still pins `paths.state_dir` to a clone-local
`brain/state/` path, migrate it to `~/.secondbrain/state` or an explicit
external state directory. Runtime state under `brain/state/` is
legacy-only for normal development.

---

## 7. Project Layout

```text
brain/                      Core Python package
  cli/                      Typer CLI assembly
  kernel/                   Runtime primitives and tool execution
  runtime/                  Shared runtime contracts and helpers
  agent/                    Bounded agent harness and turn runtime
  agent_runtime/            Planner/executor/critic runtime
  background_sessions/      Durable native, Claude, and Codex sessions
  chat/                     Chat REPL, transport, commands, sessions
  serve/                    FastAPI daemon and browser-UI backend
  context/, retrieve/       Context compilation and retrieval
  ingest/, knowledge/       Capture, ingest, promotion, knowledge flow
  memory/                   Working, episodic, and long-term memory
  workflows/, tasks/        Workflow and task execution
  automations/, routines/   Scheduled and recurring work
  work_graph/, operator/    Operator snapshot and priority surfaces
  mcp/, a2a/                Capability planes and adapters
  integrations/, connectors/ Optional integration adapters
  providers/, routing/      Model providers and routing
  quality/, eval/, autotune/ Quality, eval, and improvement loops
  patterns/                 Public offline-safe agent patterns
  ui_schema/                Generated CLI schema for UI parity
serve-ui/                   Vite/React operator UI
mac/SecondBrainMac/         SwiftUI Mac shell
tests/                      Feature-aligned pytest suite
docs/                       Published documentation
contracts/                  Schemas and committed contracts
ops/                        Workflow templates and annotation cards
templates/                  Agent and project templates
examples/                   Demo and builder examples
demo_vault/                 Committed synthetic demo content
deploy/                     Optional self-hosted integration stack
skills/                     Repo-local Codex skills
tools/                      Repository validation utilities
```

Local/generated state is normally not part of contributions:

```text
.secondbrain/
.smart-env/
vault/
backups/
out/
logs/
site/
*.egg-info/
```

---

## 8. Documentation and CLI Changes

Read [docs/INDEX.md](docs/INDEX.md) before editing the docs tree. It is the
routing table for active documentation.

If you add, remove, or rename files under `docs/`, regenerate the index:

```bash
sb codebase docs-index --write
```

If you change active implementation plans under `docs/plan/`, follow
[docs/contributor/plan-lifecycle.md](docs/contributor/plan-lifecycle.md).

For user-visible CLI changes, follow
[docs/contributor/cli-change-checklist.md](docs/contributor/cli-change-checklist.md):

```bash
sb ui-schema --write-default
sb ui-schema --check
pytest -q tests/infra/test_cli_schema_sync.py
```

Also update relevant docs/help references and inspect affected command help:

```bash
sb --help
sb chat --help
sb workflow --help
```

Validate docs with the same MkDocs command CI runs:

```bash
NO_MKDOCS_2_WARNING=true python -m mkdocs build
```

If the local virtualenv does not have the docs toolchain yet, install the same
packages used by CI:

```bash
python -m pip install mkdocs mkdocs-material "mkdocstrings[python]" pymdown-extensions
```

---

## 9. Submitting a Pull Request

1. Fork the repository and create a branch from `main`:

   ```bash
   git checkout -b feat/my-feature
   ```

2. Make a focused change. Follow existing patterns in the relevant package.

3. Add or update tests at the right level: unit, contract, integration, or
   targeted end-to-end.

4. Run the relevant validation commands. Use `sb dev review` before broad
   refactors, release work, or changes that cross multiple runtime surfaces.

5. Update docs, help text, and generated schemas when behavior or CLI surfaces
   change.

6. Commit using the convention below.

7. Open a pull request against `main` and include:
   - What changed and why
   - How you tested it
   - Any known limitations or follow-up work

Pull requests are reviewed for correctness, test coverage, local-first data
handling, policy/approval behavior, docs accuracy, and style.

---

## 10. Commit Message Convention

Use [Conventional Commits](https://www.conventionalcommits.org/):

```text
<type>(<scope>): <short summary>

<optional body>
```

Common types:

```text
feat, fix, docs, refactor, test, chore, perf
```

Examples:

```text
feat(kernel): add thinking_budget_tokens to RunBudget
fix(evals): handle empty schema_contains result sets
docs: refresh contributor quickstart
test(chat): add session resume regression coverage
chore(schema): regenerate CLI schema after context command changes
```

Keep the summary line under 72 characters. Use the body for the reason and
context, not a line-by-line restatement of the diff.

---

## 11. Known Default Skips

Some tests are intentionally skipped in normal local or CI runs because they
depend on unavailable infrastructure or are not stable as default checks:

| Test file | Why it is skipped |
|---|---|
| `tests/travel/test_travel_cognitive.py` | Hotel MCP server unavailable and known behavior drift |
| `tests/infra/test_e2e_smoke.py` | Long subprocess smoke path times out in many CI/local environments |

Other tests may use `skipif` or `importorskip` for optional tools and packages
such as `git`, `rich`, `prompt_toolkit`, `fastapi`, gRPC, or local network
ports. Do not chase skipped tests unless the task is specifically about that
dependency or fixture.

---

## 12. Security and Data Handling

SecondBrain is local-first. Keep it that way:

- Never commit API keys, tokens, cookies, or secret-bearing `.env` files.
- Never commit personal vault content.
- Never commit local runtime state, traces, approvals, or generated databases.
- Do not add live provider or connector calls to default tests.
- Any feature that writes, sends, posts, deletes, or mutates external state must
  be explicit about approval behavior.
- Destructive operations require explicit user confirmation and should prefer a
  reversible or audited path.

See [SECURITY.md](SECURITY.md) for the full security and data-handling policy.

---

## Questions

Open a [GitHub issue](https://github.com/contextosai/SecondBrain-collab/issues) for
bugs or feature requests. For architecture context, start with
[docs/components/architecture.md](docs/components/architecture.md) and
[docs/architecture/runtime-map.md](docs/architecture/runtime-map.md).
