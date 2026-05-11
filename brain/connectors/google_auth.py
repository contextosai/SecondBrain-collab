"""Shared Google OAuth2 helper for Gmail and Google Calendar connectors.

Handles token load/refresh/save with graceful re-auth prompts.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_MISSING_DEPS = (
    "Google connector requires google-auth libraries.\n"
    "Install with:  pip install google-auth google-auth-oauthlib google-api-python-client"
)

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    _GOOGLE_AVAILABLE = True
except ImportError:
    _GOOGLE_AVAILABLE = False


class GoogleAuthError(Exception):
    """Raised when authentication is required or fails."""


def ensure_credentials(
    credentials_path: Path,
    token_path: Path,
    scopes: list[str],
    *,
    no_browser: bool = False,
) -> "Credentials":
    """Load or refresh Google OAuth2 credentials.

    If the token is missing or invalid, starts an auth flow.
    Raises GoogleAuthError if the credentials file is missing (user must run sb auth first).
    Raises ImportError if google-auth libraries are not installed.
    """
    if not _GOOGLE_AVAILABLE:
        raise ImportError(_MISSING_DEPS)

    creds: Credentials | None = None

    # Load existing token
    if token_path.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_path), scopes)
        except Exception as exc:
            logger.debug("Failed to load token from %s: %s", token_path, exc)
            creds = None

    # Refresh if expired
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_token(creds, token_path)
            return creds
        except Exception as exc:
            logger.debug("Token refresh failed: %s", exc)
            creds = None

    # Valid cached credentials
    if creds and creds.valid:
        # Check that cached scopes cover requested scopes
        if _scopes_covered(creds, scopes):
            return creds
        logger.debug("Cached scopes insufficient — re-authenticating")
        creds = None

    # Need fresh auth
    if not credentials_path.exists():
        raise GoogleAuthError(
            f"Google credentials file not found: {credentials_path}\n"
            "Download your OAuth2 client credentials from Google Cloud Console and save them there.\n"  # noqa: E501
            "Then run: sb gmail auth  (or sb gcal auth)"
        )

    return _run_auth_flow(credentials_path, token_path, scopes, no_browser=no_browser)


def _run_auth_flow(
    credentials_path: Path,
    token_path: Path,
    scopes: list[str],
    *,
    no_browser: bool = False,
) -> "Credentials":
    """Run the OAuth2 InstalledAppFlow and save the resulting token."""
    if not _GOOGLE_AVAILABLE:
        raise ImportError(_MISSING_DEPS)

    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), scopes)

    if no_browser:
        creds = flow.run_console()
    else:
        try:
            creds = flow.run_local_server(port=0)
        except Exception:
            # Headless fallback
            logger.info("Browser auth failed — falling back to console flow")
            creds = flow.run_console()

    _save_token(creds, token_path)
    return creds


def _save_token(creds: "Credentials", token_path: Path) -> None:
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(creds.to_json(), encoding="utf-8")
    logger.debug("Saved OAuth2 token to %s", token_path)


def _scopes_covered(creds: "Credentials", required_scopes: list[str]) -> bool:
    """Check if cached credentials cover all required scopes."""
    if not hasattr(creds, "scopes") or not creds.scopes:
        return True  # Can't tell — assume ok
    return set(required_scopes).issubset(set(creds.scopes))
