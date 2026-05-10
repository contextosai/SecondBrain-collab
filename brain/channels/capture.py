"""Helpers for routing channel messages to the /inbound/ingest endpoint.

Used by the Telegram adapter (and any other channel that wants a
``#capture <text>`` shortcut) so the same vault-write contract applies
regardless of where the capture originated.
"""

from __future__ import annotations

import logging
import os
from typing import Any

log = logging.getLogger(__name__)

_CAPTURE_TAG = "#capture"
_TOKEN_ENV = "SB_CHANNEL_TOKEN"


def is_capture_message(text: str) -> bool:
    """Return True iff ``text`` is a free-form capture message.

    A message qualifies when it contains the ``#capture`` tag and is
    NOT a slash-command (commands like ``/ask`` continue through the
    normal gateway flow even if they happen to mention the tag).
    """
    if not text:
        return False
    stripped = text.strip()
    if stripped.startswith("/"):
        return False
    return _CAPTURE_TAG in stripped.lower()


def extract_capture_payload(
    text: str,
    *,
    source: str,
    chat_id: str,
    message_id: str,
) -> dict[str, Any]:
    """Build the JSON body for a POST to /inbound/ingest."""
    cleaned = text
    # Strip the tag (case-insensitive) plus any surrounding whitespace.
    lower = cleaned.lower()
    idx = lower.find(_CAPTURE_TAG)
    if idx != -1:
        cleaned = (cleaned[:idx] + cleaned[idx + len(_CAPTURE_TAG) :]).strip()
    if not cleaned:
        cleaned = "(empty capture)"
    filename = f"{source}-{chat_id}-{message_id}.md"
    return {"text": cleaned, "source": source, "filename": filename}


def forward_to_inbound(
    payload: dict[str, Any],
    *,
    base_url: str | None = None,
    token: str | None = None,
    timeout: float = 5.0,
    transport: Any | None = None,
) -> dict[str, Any]:
    """POST ``payload`` to the local inbound endpoint and return the JSON reply.

    ``transport`` is an optional callable(``url, headers, json``) → response
    dict, used by tests to skip the real HTTP layer.
    """
    base = base_url or os.environ.get("SB_SERVE_BASE_URL", "http://127.0.0.1:8765")
    url = base.rstrip("/") + "/inbound/ingest"
    bearer = token or os.environ.get(_TOKEN_ENV, "")
    headers = {"Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"

    if transport is not None:
        return transport(url=url, headers=headers, json=payload)

    try:
        import httpx
    except Exception as exc:  # pragma: no cover - dependency missing
        log.warning("httpx unavailable, capture forwarding skipped: %s", exc)
        return {"ok": False, "message": "httpx unavailable"}

    try:
        response = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        log.warning("forward_to_inbound failed: %s", exc)
        return {"ok": False, "message": str(exc)}
