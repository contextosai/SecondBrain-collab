"""MCP Marketplace — curated registry of SecondBrain-compatible MCP servers.

The marketplace is a local-first, curated list of well-known MCP servers that
work with SecondBrain's governed MCP layer. It does NOT make network calls; the
registry is baked in and versioned with the codebase.

Marketplace entries are discovery aids, not execution authority. A server still
has to pass local zero-trust policy before it can run.

Usage::

    from brain.mcp.marketplace import list_servers, search_servers, get_server

    servers = list_servers()
    results = search_servers("github")
    entry = get_server("github")
    print(entry.config_template)
"""

from __future__ import annotations

from .marketplace_entries import REGISTRY as _REGISTRY
from .marketplace_types import Category, MarketplaceEntry, TrustLevel


def list_servers(
    *, category: str | None = None, trust: str | None = None
) -> list[MarketplaceEntry]:
    """Return all marketplace entries, optionally filtered by category or trust level."""
    entries = list(_REGISTRY)
    if category:
        entries = [e for e in entries if e.category == category]
    if trust:
        entries = [e for e in entries if e.trust == trust]
    return entries


def search_servers(query: str) -> list[MarketplaceEntry]:
    """Case-insensitive search across name, description, tags, and id."""
    q = query.lower()
    return [
        e
        for e in _REGISTRY
        if q in e.name.lower()
        or q in e.description.lower()
        or any(q in tag for tag in e.tags)
        or q in e.id
    ]


def get_server(server_id: str) -> MarketplaceEntry | None:
    """Return a marketplace entry by ID, or None if not found."""
    return _INDEX.get(server_id)


_INDEX: dict[str, MarketplaceEntry] = {e.id: e for e in _REGISTRY}
CATEGORIES: list[str] = sorted({e.category for e in _REGISTRY})
TRUST_LEVELS: list[str] = ["trusted", "cautious", "unknown"]

__all__ = [
    "CATEGORIES",
    "TRUST_LEVELS",
    "Category",
    "MarketplaceEntry",
    "TrustLevel",
    "get_server",
    "list_servers",
    "search_servers",
]
