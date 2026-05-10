"""Standing "workspace context" injected ahead of retrieval-derived context.

A workspace context is a small, stable markdown file (default:
``<vault>/_workspace_context.md``) that every bridge invocation and every
retrieval-driven CLI call auto-prepends to the context preamble. It's the
vehicle for team-wide defaults like "you operate on the team's analytics
stack, prefer DuckDB over Postgres, …" — things every agent should know
regardless of the specific task.

It's deliberately opinionated: one file, markdown-only, capped size, no
templating. If it grows beyond that, it should become a Skill instead.
"""

from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_FILENAME = "_workspace_context.md"
_ENV_PATH = "SB_WORKSPACE_CONTEXT_PATH"
_ENV_DISABLE = "SB_WORKSPACE_CONTEXT_DISABLED"
_MAX_CHARS = 4_000


def workspace_context_path() -> Path:
    """Resolve the active workspace-context file path.

    Precedence:
    1. ``SB_WORKSPACE_CONTEXT_PATH`` env var (absolute or vault-relative)
    2. ``<vault>/_workspace_context.md``
    """
    env_override = os.environ.get(_ENV_PATH)
    if env_override:
        p = Path(env_override).expanduser()
        if not p.is_absolute():
            p = _vault_dir() / p
        return p
    return _vault_dir() / _DEFAULT_FILENAME


def is_enabled() -> bool:
    """Return False if ``SB_WORKSPACE_CONTEXT_DISABLED`` is truthy."""
    return os.environ.get(_ENV_DISABLE, "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }


def load_workspace_context() -> str:
    """Return the workspace-context content, or empty string if missing/disabled.

    The content is capped at ``_MAX_CHARS`` so one rogue edit doesn't blow
    the bridge's prompt budget.
    """
    if not is_enabled():
        return ""
    path = workspace_context_path()
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError):
        return ""
    if not text:
        return ""
    if len(text) > _MAX_CHARS:
        text = text[:_MAX_CHARS].rstrip() + "\n\n[truncated]"
    return text


def render_block(content: str | None = None) -> str:
    """Return the workspace-context block for inclusion in a prompt preamble.

    Returns an empty string when the file is absent/empty, so callers can
    unconditionally concatenate the result.
    """
    text = content if content is not None else load_workspace_context()
    if not text:
        return ""
    return (
        "# Workspace Context\n"
        "_These are the operator's standing instructions — they apply to every run._\n\n"
        f"{text}\n"
    )


def _vault_dir() -> Path:
    """Resolve the vault directory via settings, falling back to CWD/vault.

    Kept as a lightweight helper so tests can override by monkeypatching
    ``brain.config.get_vault_dir`` without importing the full settings graph.
    """
    try:
        from brain.config import get_settings

        return Path(get_settings().paths.vault)
    except Exception:
        try:
            from brain.config import get_vault_dir

            return Path(get_vault_dir())
        except Exception:
            return Path.cwd() / "vault"
