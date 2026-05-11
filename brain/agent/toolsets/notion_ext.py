"""Notion tools for the sb chat REPL and agentic harness.

Registers five tools that map directly onto NotionRESTClient operations:
  - notion_search          : full-text search across pages and databases
  - notion_get_page        : retrieve a page with rendered markdown content
  - notion_query_database  : filter/sort rows in a Notion database
  - notion_push_page       : append markdown content to a page (write-gated)
  - notion_add_comment     : add a comment to a page (write-gated)

All tools are gated on ``settings.integrations.notion_enabled`` via
``_tool_disabled_reason`` in AgentToolRegistry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_notion_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["notion_search"] = ToolSpec(
        name="notion_search",
        description=(
            "Search Notion pages and databases by keyword. "
            "Returns page titles, IDs, and last-edited times."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search text",
                },
                "filter_type": {
                    "type": "string",
                    "enum": ["page", "database"],
                    "description": "Restrict results to pages or databases (omit for both)",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Maximum results to return (default 10)",
                },
            },
            "required": ["query"],
        },
        fn=lambda args: _notion_search(registry, args),
    )

    registry.tools["notion_get_page"] = ToolSpec(
        name="notion_get_page",
        description=(
            "Retrieve a Notion page by ID. Returns the page title and its "
            "content rendered as Markdown."
        ),
        parameters={
            "type": "object",
            "properties": {
                "page_id": {
                    "type": "string",
                    "description": "Notion page UUID (with or without dashes)",
                },
            },
            "required": ["page_id"],
        },
        fn=lambda args: _notion_get_page(registry, args),
    )

    registry.tools["notion_query_database"] = ToolSpec(
        name="notion_query_database",
        description=(
            "Query rows in a Notion database. Supports optional filter and sort "
            "objects in Notion API format. Returns property values for each row."
        ),
        parameters={
            "type": "object",
            "properties": {
                "database_id": {
                    "type": "string",
                    "description": "Notion database UUID",
                },
                "filter": {
                    "type": "object",
                    "description": "Notion filter object (optional)",
                },
                "sorts": {
                    "type": "array",
                    "description": "Notion sorts array (optional)",
                    "items": {"type": "object"},
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum rows to return (default 20)",
                },
            },
            "required": ["database_id"],
        },
        fn=lambda args: _notion_query_database(registry, args),
    )

    registry.tools["notion_push_page"] = ToolSpec(
        name="notion_push_page",
        description=(
            "Append Markdown content to an existing Notion page. "
            "Requires notion write access to be enabled in settings."
        ),
        parameters={
            "type": "object",
            "properties": {
                "page_id": {
                    "type": "string",
                    "description": "Notion page UUID to append content to",
                },
                "content_md": {
                    "type": "string",
                    "description": "Markdown text to append",
                },
            },
            "required": ["page_id", "content_md"],
        },
        fn=lambda args: _notion_push_page(registry, args),
    )

    registry.tools["notion_add_comment"] = ToolSpec(
        name="notion_add_comment",
        description=(
            "Add a comment to a Notion page. "
            "Requires notion write access to be enabled in settings."
        ),
        parameters={
            "type": "object",
            "properties": {
                "page_id": {
                    "type": "string",
                    "description": "Notion page UUID to comment on",
                },
                "text": {
                    "type": "string",
                    "description": "Comment text",
                },
            },
            "required": ["page_id", "text"],
        },
        fn=lambda args: _notion_add_comment(registry, args),
    )

    # Mark write tools so the safety layer can gate them
    registry._write_tools.update({"notion_push_page", "notion_add_comment"})


# ── Tool implementations ───────────────────────────────────────────────────────


def _make_client(registry: "AgentToolRegistry"):
    """Build a NotionRESTClient from the registry's settings."""
    from brain.connectors.notion.auth import NotionAuth
    from brain.connectors.notion.client import NotionRESTClient

    auth = NotionAuth.from_env()
    return NotionRESTClient(auth)


def _notion_search(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    query = str(arguments.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}

    filter_type = str(arguments.get("filter_type", "")).strip() or None
    limit = int(arguments.get("limit") or 10)

    try:
        client = _make_client(registry)
        filter_obj = {"value": filter_type, "property": "object"} if filter_type else None
        resp = client.search(query=query, filter=filter_obj, page_size=limit)
        raw_results = resp.get("results") or []
        pages = []
        for page in raw_results[:limit]:
            from brain.connectors.notion.mapper import extract_page_title

            title = extract_page_title(page) or page.get("id", "")
            pages.append(
                {
                    "id": page.get("id", ""),
                    "title": title,
                    "object": page.get("object", ""),
                    "url": page.get("url", ""),
                    "last_edited_time": page.get("last_edited_time", ""),
                }
            )
        return {"results": pages, "count": len(pages)}
    except Exception as exc:
        return {"error": str(exc)}


def _notion_get_page(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    page_id = str(arguments.get("page_id", "")).strip()
    if not page_id:
        return {"error": "page_id is required"}

    try:
        client = _make_client(registry)
        page = client.get_page(page_id)
        blocks = client.get_block_children(page_id)

        from brain.connectors.notion.mapper import extract_page_title
        from brain.connectors.notion.markdown import blocks_to_markdown

        title = extract_page_title(page) or page_id
        content_md = blocks_to_markdown(blocks)
        return {
            "id": page_id,
            "title": title,
            "url": page.get("url", ""),
            "last_edited_time": page.get("last_edited_time", ""),
            "content_md": content_md,
        }
    except Exception as exc:
        return {"error": str(exc)}


def _notion_query_database(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    database_id = str(arguments.get("database_id", "")).strip()
    if not database_id:
        return {"error": "database_id is required"}

    filter_obj = arguments.get("filter")
    sorts = arguments.get("sorts")
    limit = int(arguments.get("limit") or 20)

    try:
        client = _make_client(registry)
        resp = client.query_data_source(
            data_source_id=database_id,
            filter=filter_obj,
            sorts=sorts,
            page_size=limit,
        )
        raw_rows = (resp.get("results") or []) if isinstance(resp, dict) else []

        from brain.connectors.notion.mapper import extract_page_title, extract_property_value

        results = []
        for row in raw_rows[:limit]:
            title = extract_page_title(row) or row.get("id", "")
            props: dict[str, str] = {}
            for prop_name, prop_val in (row.get("properties") or {}).items():
                if isinstance(prop_val, dict):
                    props[prop_name] = extract_property_value(prop_val)
            results.append(
                {
                    "id": row.get("id", ""),
                    "title": title,
                    "url": row.get("url", ""),
                    "properties": props,
                }
            )
        return {"rows": results, "count": len(results)}
    except Exception as exc:
        return {"error": str(exc)}


def _notion_push_page(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    page_id = str(arguments.get("page_id", "")).strip()
    content_md = str(arguments.get("content_md", "")).strip()
    if not page_id:
        return {"error": "page_id is required"}
    if not content_md:
        return {"error": "content_md is required"}

    if not getattr(registry.settings.integrations, "notion_write_enabled", False):
        return {
            "error": "Notion write access is disabled. Enable integrations.notion_write_enabled in settings."  # noqa: E501
        }

    try:
        from brain.connectors.notion.auth import NotionAuth
        from brain.connectors.notion.client import NotionRESTClient
        from brain.connectors.notion.policy import NotionSyncPolicy
        from brain.connectors.notion.projector import NotionProjector

        auth = NotionAuth.from_env()
        client = NotionRESTClient(auth)
        policy = NotionSyncPolicy(write_enabled=True)
        projector = NotionProjector(client, policy)
        projector.update(page_id, content_md)
        return {"ok": True, "page_id": page_id}
    except Exception as exc:
        return {"error": str(exc)}


def _notion_add_comment(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    page_id = str(arguments.get("page_id", "")).strip()
    text = str(arguments.get("text", "")).strip()
    if not page_id:
        return {"error": "page_id is required"}
    if not text:
        return {"error": "text is required"}

    if not getattr(registry.settings.integrations, "notion_write_enabled", False):
        return {
            "error": "Notion write access is disabled. Enable integrations.notion_write_enabled in settings."  # noqa: E501
        }

    try:
        from brain.connectors.notion.auth import NotionAuth
        from brain.connectors.notion.client import NotionRESTClient
        from brain.connectors.notion.comments import NotionCommentClient

        auth = NotionAuth.from_env()
        client = NotionRESTClient(auth)
        comments = NotionCommentClient(client)
        result = comments.create_comment(page_id, text)
        return {"ok": True, "comment_id": result.get("id", "")}
    except Exception as exc:
        return {"error": str(exc)}
