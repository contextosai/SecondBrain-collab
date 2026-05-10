# Getting Started

SecondBrain is a local-first runtime for retrieval, memory, governed execution,
and agent workflows. This page is the new-user path: get one grounded answer
from local demo data, then decide whether to configure your own vault,
provider-backed synthesis, or contributor tooling.

## Choose A Path

| Goal | Start here | Result |
| --- | --- | --- |
| Try SecondBrain without provider keys | `make quickstart` | Repo-local config, demo vault ingest, offline context index, citation-first answer, offline pattern demo |
| Inspect the knowledge workflow | `make demo-knowledge` | Re-runnable ingest/index/ask loop against a `.secondbrain/demo_vault` working copy |
| Configure your own workspace | `sb onboard` | Normal user config, vault path, approval mode, optional knowledge/index build |
| Contribute to the repo | [../contributor/quickstart.md](../contributor/quickstart.md) | Dev dependencies, quality gates, contributor checks |

## Prerequisites

- Python 3.11+ available as `python3`, or a newer interpreter you can pass with
  `PYTHON_BIN=/path/to/python3.12`
- `git`
- a shell that can create a virtualenv
- optional provider keys only if you want LLM synthesis or provider-backed chat

## 5-Minute Quickstart

Use the portable repo-local setup:

```bash
git clone https://github.com/contextosai/SecondBrain.git
cd SecondBrain

make quickstart
```

This creates `.venv/`, installs `secondbrain` in editable mode, writes config
under `.secondbrain/config/`, keeps state under `.secondbrain/state/`, points
the vault at `.secondbrain/demo_vault`, and asks the first demo question with
`--no-synthesize` so it works without a live model provider.

If `python3 --version` is older than 3.11, run the same target with an explicit
interpreter:

```bash
make quickstart PYTHON_BIN=/path/to/python3.12
```

### What Success Looks Like

`make quickstart` ends with a clearly-marked success banner that doubles as a
verification step — it re-runs the offline context index and the ReAct demo,
asserts both worked, and prints next steps for demo exploration, your own vault,
and contributor work. A successful run finishes with output like:

```
============================================================
  SecondBrain quickstart complete
============================================================

  Config:        .../.secondbrain/config/config.yaml
  State:         .../.secondbrain/state
  Demo vault:    .../.secondbrain/demo_vault
  Indexed rows:  <N>
  Demo Q&A:      OK (citation-first, no provider key)
  ReAct demo:    OK (LocalEchoProvider, <N> steps)

  Next steps:
    1) sb ask "What is blocking the Orion release?" --no-synthesize
    2) sb pack "Summarize the Orion launch state"
    3) sb onboard --vault "$PWD/vault" --approval-mode safe --skip-knowledge --skip-index
    4) docs/getting-started/index.md      # user path
    5) docs/contributor/quickstart.md     # contributor path
============================================================
```

If you do not see that banner, the verification failed and the make target
exits non-zero — re-run `sb doctor`, then check the step that errored above
the banner. Underneath, the banner asserts:

- `sb doctor` finds the repo-local config, state directory, and demo vault.
- `sb context index` reports `Indexed rows > 0`.
- `sb ask --no-synthesize` returns `Relevant Content` with citations from the
  Orion demo notes, decisions, meetings, and open loops.
- `examples/patterns/01_react_agent.py` runs with the offline-friendly pattern
  provider and the in-process verifier confirms `ReAct demo: OK`.

## Run The Steps Manually

If you want to see or repeat the individual operations:

```bash
make setup
make doctor-local
make demo-knowledge
python examples/patterns/01_react_agent.py
```

To run `sb` directly against the repo-local demo state:

```bash
source .venv/bin/activate

export SB_CONFIG=$PWD/.secondbrain/config/config.yaml
export SB_STATE_DIR=$PWD/.secondbrain/state
export SB_VAULT_DIR=$PWD/.secondbrain/demo_vault

sb doctor
sb ingest "$SB_VAULT_DIR/00_inbox/orion-launch-notes.md"
sb ingest "$SB_VAULT_DIR/03_decisions/2026-04-18-release-scope.md"
sb ingest "$SB_VAULT_DIR/04_meetings/2026-04-19-product-sync.md"
sb context index
sb ask "What are the main active priorities for the Orion release?" --no-synthesize
```

Good first demo questions:

- `What are the main active priorities for the Orion release?`
- `What is blocking the Orion release?`
- `Who owns the Orion follow-ups?`
- `What open loops remain before launch?`

## 15-Minute Onboarding With Your Own Vault

Use this path after the demo works and you want normal user defaults rather than
the repo-local demo environment:

```bash
source .venv/bin/activate
mkdir -p vault

sb onboard --vault "$PWD/vault" --approval-mode safe --skip-knowledge --skip-index
sb home
```

Add markdown, text, or PDF files to `vault/`, then build the first local
knowledge loop:

```bash
sb ingest vault/
sb context index
sb ask "What changed this week?" --no-synthesize
```

If your vault already has useful files, `sb onboard` can do the first build for
you:

```bash
sb onboard --vault "$PWD/vault" --approval-mode safe --build-knowledge --build-index
```

## Provider-Backed Features

The quickstart deliberately avoids requiring provider keys. That is enough for:

- `make demo-knowledge`
- citation-first `sb ask --no-synthesize`
- context indexing and context-pack inspection
- `brain.patterns` examples that use offline-friendly providers

For synthesized answers, provider-backed chat, and live model calls, add keys
from `.env.example` or your shell environment and follow
[provider-keys.md](../how-to/provider-keys.md). Once a provider is configured, remove
`--no-synthesize` or pass `--provider` and `--model`.

## First Mental Model

The core local knowledge loop is:

1. `sb ingest <path>` captures files and promotes useful facts, decisions, and
   open loops into local stores.
2. `sb context index` builds the optional offline context index from promoted
   knowledge and bounded evidence.
3. `sb ask`, `sb pack`, and `sb chat` assemble task-specific context from that
   local state.

For more detail, read [../guides/ingest-and-context.md](../how-to/ingest-and-index.md).

## Troubleshooting

### `state/` is missing from a fresh checkout

That is expected. `state/` (and the legacy `brain/state/`) is **gitignored
local runtime data** — vector indexes, sqlite databases, ingest artifacts,
and generated fixtures. It is regenerated per-machine from your vault and
config; nobody pushes it.

To populate it, run any of:

```bash
sb onboard          # guided first-run, builds knowledge + index
sb ingest <path>    # add a folder or file to the index
sb context index    # build the offline context index
```

The directory layout is created automatically. SecondBrain auto-migrates a
legacy `state/chroma/` folder into `state/retrieval/` on the first run with
the default LanceDB backend, or run `sb memory migrate --from chroma --to
lancedb` to do it explicitly.

### `sb doctor` reports state directory failures

Use the repo-local config when you are following the demo path:

```bash
export SB_CONFIG=$PWD/.secondbrain/config/config.yaml
export SB_STATE_DIR=$PWD/.secondbrain/state
export SB_VAULT_DIR=$PWD/.secondbrain/demo_vault
sb doctor
```

### The first answer tries to call a provider

Use the citation-first form:

```bash
sb ask "What are the main active priorities for the Orion release?" --no-synthesize
```

Provider synthesis is useful later, but the first demo should prove retrieval
and grounding without depending on network access.

### Ingest says files were skipped

That is normal on repeat runs. The ingest pipeline is incremental and skips
unchanged files. Continue with:

```bash
sb context index
sb ask "What is blocking the Orion release?" --no-synthesize
```

### The repo feels too broad

Start with the supported surfaces:

- `sb` setup, doctor, ingest, context, ask, pack, and onboard flows
- `.secondbrain/demo_vault` for local runs and `demo_vault/` as committed source fixtures
- `brain.sdk`
- `brain.patterns`
- the demos linked from [../README.md](../index.md)
