# Demo Vault

This directory contains safe synthetic source fixtures for public quickstarts.
`make setup` copies these files to `.secondbrain/demo_vault` and points the
repo-local config at that working copy, so ingest can write normalized notes
without mutating committed fixtures. The content describes a fictional team
preparing the `Orion` release.

## Files

- `00_inbox/orion-launch-notes.md` - launch priority, blocker, risk, TODO, and
  open loop
- `03_decisions/2026-04-18-release-scope.md` - active release-scope decision and
  follow-up owners
- `04_meetings/2026-04-19-product-sync.md` - meeting notes explaining the
  local-first demo story

## Demo Commands

From the repo root:

```bash
make setup
make doctor-local
make demo-knowledge
```

Or run the underlying commands directly:

```bash
export SB_CONFIG=$PWD/.secondbrain/config/config.yaml
export SB_STATE_DIR=$PWD/.secondbrain/state
export SB_VAULT_DIR=$PWD/.secondbrain/demo_vault

sb ingest "$SB_VAULT_DIR/00_inbox/orion-launch-notes.md"
sb ingest "$SB_VAULT_DIR/03_decisions/2026-04-18-release-scope.md"
sb ingest "$SB_VAULT_DIR/04_meetings/2026-04-19-product-sync.md"
sb context index
sb ask "What are the main active priorities for the Orion release?" --no-synthesize
```

## Good Demo Questions

- `What are the main active priorities for the Orion release?`
- `What is blocking the Orion release?`
- `Who owns the Orion follow-ups?`
- `What open loops remain before launch?`

Use `--no-synthesize` for the first run so the answer is citation-first and does
not depend on provider keys or network access. Remove it later to test
provider-backed synthesis.
