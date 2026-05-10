# SecondBrain Contributor Quickstart

This is the main setup path for contributors working from a user-owned local
checkout.

## Purpose

- Bring up a working local checkout.
- Verify the current CLI and state layout.
- Run the project quality gate before or after changes.

## Prerequisites

- Python `3.11+`
- local checkout of the repo
- virtualenv support
- optional provider keys if you want live LLM-backed flows

## 1. Install

```bash
mkdir -p ~/Code
cd ~/Code
git clone https://github.com/contextosai/SecondBrain.git
cd SecondBrain

python3 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip setuptools wheel
pip install -e ".[dev]"
```

Use a directory you own, such as `~/Code/SecondBrain`, `~/src/SecondBrain`, or
another workspace under your home directory. Avoid cloning into `/opt` for
normal development: on macOS and many Linux systems `/opt` is root-owned, which
can force `sudo` into ordinary edit, install, and test commands.

If your default `python3` is older than 3.11, create the virtualenv with a newer
binary, for example `python3.12 -m venv .venv`, or use the repo setup target
with `make setup PYTHON_BIN=/path/to/python3.12`.

After activation, run Python commands through the virtualenv. If your shell does
not expose a bare `python`, use `.venv/bin/python` directly, for example
`.venv/bin/python -m pytest -q`.

Use `sb` as the primary entrypoint after the editable install. The wrapper script `./scripts/sb` is still available when you explicitly need it.

## 2. Run First-Time Setup

```bash
sb onboard
sb doctor
make help
```

`sb onboard` is the guided first-run path. It persists local defaults, can build promoted knowledge, and can optionally build the offline context index. `sb doctor` checks the environment and suggests next commands based on the current state.

Useful help pages:

```bash
sb --help
sb onboard --help
sb doctor --help
sb chat --help
sb dev review --help
```

## 3. Build A Minimal Working Loop

```bash
sb ingest vault/
sb context index
sb ask "What changed this week?"
```

That validates ingest, retrieval, and the optional offline index on a local checkout.

### About the `state/` directory

After your first ingest or query, you'll see a `state/` directory appear at the
repo root (and possibly `brain/state/` for legacy installs). **This is local
runtime data — vector indexes, sqlite databases, ingest artifacts, generated
fixtures — and it is gitignored on purpose.** It is regenerated per-machine
from your vault and config; it is not, and should not be, shared in git.

If a teammate sees their checkout missing `state/`, that is the expected
empty state. They populate it by running `sb ingest`, `sb context index`,
or `sb onboard` locally. SecondBrain auto-creates the directory layout the
first time it needs it, and auto-migrates legacy `state/chroma/` data into
`state/retrieval/` on the first run with the default LanceDB backend.

Run `sb memory migrate --from chroma --to lancedb` to trigger that migration
explicitly, or `sb doctor` to inspect the current backend and storage layout.

## 4. Run The Contributor Quality Gate

```bash
sb dev review
```

This is the preferred pre-PR command. It runs the project formatting, linting, type-check, and test steps in one place.

Lower-level commands are still useful when you want a narrower loop:

```bash
ruff check .
pytest -q
make docs
sb quality harness audit --changed-only --json
```

For component-specific loops, use
[component-test-entrypoints.md](component-test-entrypoints.md). Prefer the
smallest loop that covers the source area you changed, then broaden only when
the change crosses a runtime, UI, or docs boundary.

For agent-directed work, use [agent-operability.md](agent-operability.md) to
choose the task template, autonomy level, and failure-promotion path before
expanding scope.

## If You Already Cloned Into `/opt`

If your checkout is root-owned under `/opt`, prefer moving it into a user-owned
workspace:

```bash
mkdir -p ~/Code
sudo mv /opt/SecondBrain ~/Code/SecondBrain
sudo chown -R "$USER":"$(id -gn)" ~/Code/SecondBrain
cd ~/Code/SecondBrain
```

If you intentionally keep that checkout under `/opt`, take ownership of only the
repo checkout, not the whole `/opt` tree:

```bash
sudo chown -R "$USER":"$(id -gn)" /opt/SecondBrain
```

## 5. Doc-Specific Validation

When you change docs, verify that the published docs build and that examples still match the current CLI:

```bash
make docs
sb --help
sb chat --help
sb workflow --help
```

## Next Reads

- `CONTRIBUTING.md` in the repo root
- [agent-operability.md](agent-operability.md)
- [../reference/cli.md](../reference/cli.md)
- [../explanation/architecture.md](../explanation/architecture.md)
