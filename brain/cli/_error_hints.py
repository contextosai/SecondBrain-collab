"""Structured error hints for CLI JSON output.

When the CLI is running in JSON mode (--json flag), errors are enriched with
a `hint` field containing the literal next command the agent or user should
run to resolve the problem.

Pattern: classify the exception or error message → look up a hint → emit a
structured envelope ``{"ok": false, "error": {"type": ..., "message": ...,
"hint": ...}}``.

Hints are kept short and actionable — they contain exact CLI commands.
"""

from __future__ import annotations

import json
import sys
from typing import Any


# ── hint registry ─────────────────────────────────────────────────────────────

# (substring_to_match_in_lower_message, error_type, hint)
_HINT_TABLE: list[tuple[str, str, str]] = [
    # Vector store / indexing
    (
        "no documents",
        "not_indexed",
        "Run `sb context index` to build the vector index, then retry.",
    ),
    (
        "vector store is empty",
        "not_indexed",
        "Run `sb context index` to build the vector index, then retry.",
    ),
    (
        "index not found",
        "not_indexed",
        "Run `sb context index` to build the vector index, then retry.",
    ),
    # Provider / API key
    (
        "api key",
        "missing_credential",
        "Set ANTHROPIC_API_KEY (or OPENAI_API_KEY) in your environment and retry.",
    ),
    (
        "anthropic",
        "provider_error",
        "Check your ANTHROPIC_API_KEY or try `sb agentic run --provider openai`.",
    ),
    (
        "provider unavailable",
        "provider_error",
        "Try `sb agentic run --provider openai` or check network connectivity.",
    ),
    # Database / state
    (
        "no such table",
        "db_not_initialised",
        "Run `sb doctor` to initialise the database, then retry.",
    ),
    (
        "database",
        "db_error",
        "Run `sb doctor` to check database health.",
    ),
    # Vault
    (
        "vault",
        "vault_error",
        "Check that your vault path exists: `sb doctor`.",
    ),
    # Auth
    (
        "authentication",
        "auth_error",
        "Re-run with valid credentials or check `sb doctor`.",
    ),
    # Generic fallback
    (
        "",
        "internal_error",
        "Run `sb doctor` for diagnostics.",
    ),
]


def _classify(message: str) -> tuple[str, str]:
    """Return (error_type, hint) for the given error message."""
    lowered = message.lower()
    for substr, etype, hint in _HINT_TABLE:
        if substr in lowered:
            return etype, hint
    return "internal_error", "Run `sb doctor` for diagnostics."


# ── envelope helpers ──────────────────────────────────────────────────────────


def error_envelope(
    message: str,
    *,
    error_type: str | None = None,
    hint: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a structured error envelope dict."""
    etype, auto_hint = _classify(message)
    envelope: dict[str, Any] = {
        "ok": False,
        "error": {
            "type": error_type or etype,
            "message": message,
            "hint": hint or auto_hint,
        },
    }
    if extra:
        envelope.update(extra)
    return envelope


def emit_json_error(
    message: str,
    *,
    error_type: str | None = None,
    hint: str | None = None,
    extra: dict[str, Any] | None = None,
    exit_code: int = 1,
) -> None:
    """Print a JSON error envelope to stdout and exit with *exit_code*."""
    env = error_envelope(message, error_type=error_type, hint=hint, extra=extra)
    print(json.dumps(env, ensure_ascii=False))
    sys.exit(exit_code)
