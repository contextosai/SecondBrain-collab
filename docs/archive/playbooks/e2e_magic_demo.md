# E2E Magic Demo (Offline)

This demo runs SecondBrain as a real user flow with no external network dependency.

## What It Demonstrates

- Isolated runtime state via temporary `SB_STATE_DIR`, `SB_VAULT_DIR`, and `SB_CONFIG`
- CLI smoke path: help, ingest, and grounded retrieval (`ask`)
- Meeting workflow extraction (`decisions meeting --engine local`) from transcript fixtures
- A generated Decision Catalog JSON record artifact
- Non-interactive chat REPL smoke using local provider (`local-echo`) and `/pack`
- Session persistence: export, import, and resume with prior context
- Synthetic conversation simulation build/run with offline `chat` + `autotune` surfaces

## Run Locally

```bash
scripts/e2e_smoke.sh
```

Optional debug mode (preserve temp state):

```bash
SB_E2E_KEEP_TMP=1 scripts/e2e_smoke.sh
```

## Run Via Pytest

```bash
uv run pytest tests/test_e2e_smoke.py -q
```

## Notes

- The script validates an existing local environment (`.venv`) instead of downloading dependencies.
- Fixtures are sourced from `.e2e/fixtures/` and copied into an isolated temp vault at runtime.
- Chat smoke is deterministic and offline by forcing `--provider local --model local-echo --web off`.
- Synthetic simulations are sourced from `brain/simulations/suites/general_chat.yaml` and write reports under `out/simulations/general_chat/`.
