"""Deterministic profile and keyword hints for MCP capability exposure."""

from __future__ import annotations

PROFILE_HINTS: dict[str, tuple[str, ...]] = {
    "default": ("read", "list", "lookup", "search", "resource"),
    "research": ("search", "read", "resource", "prompt", "document", "reference"),
    "travel": ("flight", "hotel", "trip", "booking", "itinerary"),
    "coding": ("repo", "issue", "pull", "commit", "code", "build"),
    "ops": ("incident", "alert", "sentry", "jira", "release", "deploy"),
    "productivity": ("calendar", "email", "task", "slack", "message"),
}

TOOL_SET_HINTS: dict[str, tuple[str, ...]] = {
    "research": ("search", "resource", "prompt", "read", "reference"),
    "travel": ("flight", "hotel", "trip", "itinerary"),
    "code": ("repo", "issue", "pull", "commit", "code"),
    "connectors": ("jira", "github", "calendar", "email", "task", "slack"),
    "browser": ("browser", "page", "click", "form"),
}
