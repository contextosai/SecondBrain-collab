# `brain/security`

This package contains shared security primitives used across SecondBrain's
local runtime, CLI, gateway, orchestration, and MCP surfaces.

It is intentionally small and dependency-light. The modules here provide common
helpers for:

- redacting sensitive values before they reach logs, traces, audit rows, or
  user-facing error payloads
- recording and checking consent grants for sensitive operation scopes
- scanning retrieved content for prompt-injection patterns before it is passed
  into model context
- sanitizing terminal output so control characters and invisible Unicode cannot
  corrupt the terminal or hide injected text

## Module Map

- `__init__.py`: stable package exports for the security helpers.
- `redaction.py`: recursive redaction for strings, lists, and dictionaries.
- `consent.py`: SQLite-backed `ConsentStore` for subject/scope grants.
- `content_safety.py`: prompt-injection scanner and configured warn/block
  application helper.
- `sanitize.py`: ANSI, C0-control, and dangerous-Unicode stripping helpers for
  terminal output.

## Public API

Import shared helpers from `brain.security` when possible:

```python
from brain.security import (
    ConsentStore,
    content_safety_apply,
    redact_payload,
    redact_text,
    sanitize_for_terminal,
    scan,
)
```

Use module-local imports only when a caller needs a lower-level helper such as
`strip_ansi`, `strip_c0_controls`, `strip_dangerous_unicode`, or
`is_dangerous_unicode`.

## Redaction

`redact_text()` replaces common sensitive strings with `"[REDACTED]"`.
Current patterns cover:

- email addresses
- US phone numbers
- US Social Security number format
- OpenAI-style `sk-...` keys
- AWS access key IDs

`redact_payload()` applies the same rules recursively to string values in lists
and dictionaries. It is used by gateway, trust, orchestrator, workflow, and
agent-runtime code before persisting or displaying potentially sensitive
payloads.

Keep this layer conservative. It is a last-mile safety helper, not a substitute
for policy checks, consent gates, or intentionally scoped persistence.

## Consent

`ConsentStore` records grant/deny decisions in the configured state database.
Each consent row includes:

- `subject_id`
- `scope`
- `granted`
- `source`
- optional `expires_at`
- optional metadata JSON
- creation and update timestamps

`has_grant(subject_id, scope)` returns true only when the latest row for that
subject and scope is granted and not expired. Missing rows, explicit denies, and
expired grants all evaluate to false.

Consent is one policy input. Callers that execute sensitive actions should still
run their normal permission, approval, and governance checks.

## Content Safety

`scan()` checks text for prompt-injection patterns that can appear in retrieved
vault chunks or other untrusted context. Built-in rule IDs include:

- `instruction_override`
- `role_injection`
- `system_prompt_leak`
- `delimiter_smuggle`
- `jailbreak_pattern`

`content_safety_apply()` returns `(text, ScanResult)` and applies the configured
mode:

- `SB_CONTENT_SAFETY_MODE=off`: skip scanning and return a safe result.
- `SB_CONTENT_SAFETY_MODE=warn`: default. Return original text and log matches.
- `SB_CONTENT_SAFETY_MODE=block`: replace flagged text with a content-safety
  notice.

The scanner is designed to fail open on exceptions or timeouts so retrieval is
not blocked by scanner bugs. Callers that need stronger guarantees should add a
separate policy gate around the call site.

## Terminal Sanitization

`sanitize_for_terminal()` is for terminal-oriented, non-JSON output. It strips:

- ANSI CSI, OSC, and bare escape sequences
- C0 control characters except tab, line feed, and carriage return
- BiDi marks, overrides, embeddings, and isolates
- zero-width characters and byte-order marks
- Unicode line and paragraph separators

Do not apply terminal sanitization to raw JSON payloads. Programmatic consumers
should receive original structured values, while display surfaces can sanitize
their rendered strings.

## Ownership Boundary

This package should remain focused on reusable security primitives.

Put these here:

- generic redaction helpers
- consent-record access helpers
- prompt-injection scanning rules
- terminal-output sanitizers

Do not put these here:

- feature-specific approval flows
- gateway lifecycle orchestration
- MCP capability policy logic
- UI rendering or product-specific trust summaries
- external provider or connector implementations

Those responsibilities belong in their owning runtime packages and should call
into `brain.security` for shared primitives.

## Validation

Focused test loop:

```bash
pytest -q tests/security
```

Related integration coverage:

```bash
pytest -q tests/infra/test_constructs_foundations.py
```
