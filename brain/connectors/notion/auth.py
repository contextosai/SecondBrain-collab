"""Notion authentication helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dot_env() -> None:
    """Load the repo .env (and siblings) into os.environ if not already done.

    Mirrors the logic in brain.cli._bootstrap_env() so that scripts and
    library callers that do not go through the CLI still pick up tokens
    stored in the project .env file.  Uses override=False so explicit
    environment variables always win.
    """
    try:
        from dotenv import load_dotenv
    except Exception:
        return

    repo_root = Path(__file__).resolve().parents[3]  # …/brain/connectors/notion/ → repo root
    keys_env_default = Path.home() / ".config" / "secondbrain" / "keys.env"
    keys_env_file = Path(os.environ.get("SB_KEYS_ENV_FILE", str(keys_env_default))).expanduser()

    for env_file in (repo_root / ".env", repo_root / ".env.local", keys_env_file):
        if env_file.is_file():
            load_dotenv(env_file, override=False)


@dataclass
class NotionAuth:
    """Holds the Notion integration token.

    Internal integrations (tied to one workspace) are the primary auth
    mechanism. Public OAuth can be layered in later by adding
    ``oauth_token`` / ``refresh_token`` fields here without breaking callers.
    """

    token: str
    token_env: str = "NOTION_TOKEN"

    @classmethod
    def from_env(cls, env_var: str = "NOTION_TOKEN") -> "NotionAuth":
        """Build from environment variable or .env file, empty string if unset.

        Resolution order (first non-empty wins):
          1. ``env_var`` already present in ``os.environ``
          2. ``env_var`` loaded from ``<repo-root>/.env``
          3. ``env_var`` loaded from ``<repo-root>/.env.local``
          4. ``env_var`` loaded from ``~/.config/secondbrain/keys.env``
          5. Empty string (token will be missing; ``is_configured()`` returns False)
        """
        # Load .env files before reading so scripts outside the CLI also benefit.
        _load_dot_env()
        return cls(token=os.environ.get(env_var, ""), token_env=env_var)

    def is_configured(self) -> bool:
        """Return True if a non-empty token is present."""
        return bool(self.token)
