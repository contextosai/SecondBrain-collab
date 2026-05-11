"""Spec-aligned MCP tool definitions for local context search."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from brain.storage.context_db import ContextDB

_HELP_RESOURCE_URI = "secondbrain://context/help"
_STATUS_RESOURCE_URI = "secondbrain://context/status"
_SEARCH_RESOURCE_TEMPLATE_URI = "secondbrain://context/search{?query,limit}"


SEARCH_LOCAL_CONTEXT_TOOL: dict[str, Any] = {
    "name": "search_local_context",
    "title": "Search Local Context",
    "description": (
        "Search the user's locally captured screen and audio context for recent matches."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Full-text query to search for in local context.",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of matches to return.",
                "minimum": 1,
                "maximum": 20,
                "default": 5,
            },
        },
        "required": ["query"],
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True},
}

SUMMARIZE_LOCAL_CONTEXT_PROMPT: dict[str, Any] = {
    "name": "summarize_local_context",
    "title": "Summarize Local Context",
    "description": "Build a grounded summary from recent local context matches.",
    "arguments": [
        {
            "name": "query",
            "title": "Query",
            "description": "Full-text query to search for in local context.",
            "required": True,
        },
        {
            "name": "limit",
            "title": "Limit",
            "description": "Maximum number of matching context records to include.",
            "required": False,
        },
    ],
}


def _safe_search_context(db: ContextDB, query: str, limit: int) -> list[dict[str, Any]]:
    try:
        return db.search_context(query, limit)
    except Exception:
        escaped = query.replace('"', "")
        if not escaped:
            raise
        return db.search_context(f'"{escaped}"', limit)


def _normalize_limit(raw_limit: Any) -> int:
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc
    return max(1, min(limit, 20))


def _recent_query_suggestions(prefix: str, *, limit: int = 20) -> list[str]:
    db = ContextDB()
    try:
        cursor = db.conn.cursor()
        values: list[str] = []
        cursor.execute(
            """
            SELECT window_title, app_name, extracted_text
            FROM screen_events
            ORDER BY timestamp DESC
            LIMIT 40
            """
        )
        for row in cursor.fetchall():
            for item in row:
                if isinstance(item, str) and item.strip():
                    values.append(item.strip())
        cursor.execute(
            """
            SELECT speaker, transcript
            FROM audio_segments
            ORDER BY timestamp DESC
            LIMIT 20
            """
        )
        for row in cursor.fetchall():
            for item in row:
                if isinstance(item, str) and item.strip():
                    values.append(item.strip())
    except Exception:
        values = []
    finally:
        db.close()

    base_defaults = [
        "email",
        "meeting",
        "calendar",
        "slack",
        "notion",
        "project",
        "docs",
        "research",
    ]
    seen: set[str] = set()
    suggestions: list[str] = []
    needle = prefix.strip().lower()
    for raw in [*values, *base_defaults]:
        for candidate in [raw, *raw.replace("/", " ").replace("-", " ").split()]:
            normalized = candidate.strip().lower()
            if len(normalized) < 3:
                continue
            if needle and not normalized.startswith(needle):
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            suggestions.append(normalized)
            if len(suggestions) >= limit:
                return suggestions
    return suggestions


def complete(
    ref: dict[str, Any], argument: dict[str, Any], context: dict[str, Any] | None
) -> dict[str, Any]:
    del context  # Reserved for future context-aware completions.
    ref_type = str(ref.get("type", "")).strip()
    arg_name = str(argument.get("name", "")).strip()
    arg_value = str(argument.get("value", "")).strip()
    if ref_type == "ref/prompt" and str(ref.get("name", "")).strip() == "summarize_local_context":
        if arg_name == "query":
            values = _recent_query_suggestions(arg_value)
            return {"completion": {"values": values, "total": len(values), "hasMore": False}}
        if arg_name == "limit":
            values = [value for value in ["1", "3", "5", "10", "20"] if value.startswith(arg_value)]
            return {"completion": {"values": values, "total": len(values), "hasMore": False}}
    if (
        ref_type == "ref/resource"
        and str(ref.get("uri", "")).strip() == _SEARCH_RESOURCE_TEMPLATE_URI
    ):
        if arg_name == "query":
            values = _recent_query_suggestions(arg_value)
            return {"completion": {"values": values, "total": len(values), "hasMore": False}}
        if arg_name == "limit":
            values = [value for value in ["1", "3", "5", "10", "20"] if value.startswith(arg_value)]
            return {"completion": {"values": values, "total": len(values), "hasMore": False}}
    raise ValueError("unsupported completion reference or argument")


def list_tools() -> list[dict[str, Any]]:
    return [SEARCH_LOCAL_CONTEXT_TOOL]


def list_prompts() -> list[dict[str, Any]]:
    return [SUMMARIZE_LOCAL_CONTEXT_PROMPT]


def list_resources() -> list[dict[str, Any]]:
    return [
        {
            "name": "context_help",
            "title": "Local Context Help",
            "uri": _HELP_RESOURCE_URI,
            "description": "Describes the local context MCP surfaces exposed by SecondBrain.",
            "mimeType": "text/markdown",
            "annotations": {"audience": ["user", "assistant"], "priority": 0.8},
        },
        {
            "name": "context_status",
            "title": "Local Context Status",
            "uri": _STATUS_RESOURCE_URI,
            "description": "Summarizes the local MCP context server capabilities and defaults.",
            "mimeType": "application/json",
            "annotations": {"audience": ["assistant"], "priority": 0.6},
        },
    ]


def list_resource_templates() -> list[dict[str, Any]]:
    return [
        {
            "name": "context_search",
            "title": "Local Context Search",
            "uriTemplate": _SEARCH_RESOURCE_TEMPLATE_URI,
            "description": "Search the captured local context using a query and optional limit.",
            "mimeType": "application/json",
            "annotations": {"audience": ["assistant"], "priority": 1},
        }
    ]


def search_local_context(query: str, limit: int = 5) -> dict[str, Any]:
    """Search durable local context and return structured results."""
    db = ContextDB()
    try:
        results = _safe_search_context(db, query, limit)
        return {
            "query": query,
            "limit": limit,
            "count": len(results),
            "results": results,
            "text": (
                "No recent context found matching query."
                if not results
                else json.dumps(results, indent=2)
            ),
        }
    except Exception as exc:
        return {
            "query": query,
            "limit": limit,
            "count": 0,
            "results": [],
            "text": f"Local context search failed: {exc}",
            "error": str(exc),
        }
    finally:
        db.close()


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name != SEARCH_LOCAL_CONTEXT_TOOL["name"]:
        raise ValueError(f"Unknown MCP tool: {name}")
    query = str(arguments.get("query", "")).strip()
    if not query:
        raise ValueError("query is required")
    limit = _normalize_limit(arguments.get("limit", 5))
    return search_local_context(query=query, limit=limit)


def read_resource(uri: str) -> dict[str, Any]:
    if uri == _HELP_RESOURCE_URI:
        text = (
            "# SecondBrain Local Context MCP\n\n"
            "- Tool: `search_local_context`\n"
            "- Prompt: `summarize_local_context`\n"
            "- Resource template: `secondbrain://context/search{?query,limit}`\n\n"
            "Use the tool for direct structured retrieval, the prompt for summarization flows, "
            "and the search resource template when a client prefers resource reads."
        )
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "text/markdown",
                    "text": text,
                }
            ]
        }
    if uri == _STATUS_RESOURCE_URI:
        payload = {
            "tools": [row["name"] for row in list_tools()],
            "prompts": [row["name"] for row in list_prompts()],
            "resources": [row["uri"] for row in list_resources()],
            "resourceTemplates": [row["uriTemplate"] for row in list_resource_templates()],
            "defaultSearchLimit": 5,
            "maxSearchLimit": 20,
        }
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, indent=2),
                }
            ]
        }
    parsed = urlparse(uri)
    if f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == "secondbrain://context/search":
        values = parse_qs(parsed.query)
        query = str((values.get("query") or [""])[0]).strip()
        if not query:
            raise ValueError("search resource requires query")
        limit = _normalize_limit((values.get("limit") or ["5"])[0])
        payload = search_local_context(query=query, limit=limit)
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, indent=2),
                }
            ]
        }
    raise ValueError(f"Unknown MCP resource: {uri}")


def get_prompt(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name != SUMMARIZE_LOCAL_CONTEXT_PROMPT["name"]:
        raise ValueError(f"Unknown MCP prompt: {name}")
    query = str(arguments.get("query", "")).strip()
    if not query:
        raise ValueError("query is required")
    limit = _normalize_limit(arguments.get("limit", "5"))
    payload = search_local_context(query=query, limit=limit)
    resource_uri = f"secondbrain://context/search?query={quote(query, safe='')}&limit={limit}"
    return {
        "description": SUMMARIZE_LOCAL_CONTEXT_PROMPT["description"],
        "messages": [
            {
                "role": "user",
                "content": {
                    "type": "text",
                    "text": (
                        f"Summarize what the user's local context shows about '{query}'. "
                        "Use only the supplied results and be explicit about uncertainty."
                    ),
                },
            },
            {
                "role": "assistant",
                "content": {
                    "type": "text",
                    "text": (
                        f"Search results for '{query}' (limit {limit}) from {resource_uri}:\n"
                        f"{payload.get('text', '')}"
                    ),
                },
            },
        ],
    }
