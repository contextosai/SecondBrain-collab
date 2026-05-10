# Security Policy

Please do not open public issues for vulnerabilities.

Report security issues privately via GitHub Security Advisories or email: security@contextos.ai.

Do not include real secrets, personal vaults, private memory DBs, or production credentials in bug reports.

# Security and Data Handling

## Local-First Defaults

- The `sb` CLI and `sb serve` daemon run locally.
- State is stored in the local `state_dir` (`~/.secondbrain/state` by default, or `SB_STATE_DIR`).
- The daemon binds to `127.0.0.1` only.
- Daemon auth uses a local token file: `<state_dir>/serve_auth.json`.

## What Stays Local

- SQLite state (`events.db`, chat history, traces, approvals, memory).
- Ingested source files and vault content.
- Generated CLI schema (`brain/ui_schema/cli_schema.json`).
- Approval request/decision records.

## What May Leave the Device

When you invoke provider-backed features (for example chat completion with OpenAI/Gemini/Anthropic), request content can be sent to that provider API according to your selected command/profile/provider settings.

No cloud dependency is required for UI command discovery, CLI execution, approval flow, run/trace inspection, or local search metadata browsing.

## Secrets

- Provider API keys are read from your environment/configuration (`OPENAI_API_KEY`, `GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, etc.).
- Do not commit secret-bearing `.env` files.
- Restrict filesystem permissions for your state/config directories.

## Recommended Hardening

- Keep daemon auth enabled (do not use `sb serve --no-auth` except local debugging).
- Keep approval enforcement enabled (default) for side-effecting daemon CLI runs.
- Run on trusted local machines/accounts only.
- Prefer repo-local config/state during review or CI-like evaluation when you do not want to touch an existing personal `~/.secondbrain` setup.
