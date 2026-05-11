"""Notion MCP client for workspace knowledge retrieval.

Supports two server configurations:

- **Notion hosted MCP** (remote, user-OAuth):
    ``notion_remote`` — hosted at ``https://mcp.notion.com/mcp``
    Authenticated via OAuth bearer token (NOTION_MCP_TOKEN).
    Best for interactive use; not ideal for headless automation.
    See: https://developers.notion.com/guides/mcp

- **Notion local MCP** (stdio, integration token):
    ``notion_local`` — runs ``npx @notionhq/notion-mcp-server``
    Authenticated via Notion integration secret (NOTION_TOKEN).
    Better for server-side and scripted use cases.
    Install: ``npm install -g @notionhq/notion-mcp-server``

Both servers expose the same 22 tools from the official Notion MCP server
(``@notionhq/notion-mcp-server`` v2.x, Notion API version 2025-09-03).

Notion MCP tool names (22 total)
---------------------------------
Search:
- ``notion_search``                    → {query, filter?: {value: "page"|"database"}}

Page operations:
- ``retrieve-a-page``                  → {page_id}
- ``retrieve-a-page-property``         → {page_id, property_id}
- ``update-page-properties``           → {page_id, properties}
- ``create-a-page``                    → {parent, properties, children?}
- ``archive-a-page``                   → {page_id}
- ``move-page``                        → {page_id, parent_id}

Block operations:
- ``retrieve-block-children``          → {block_id, start_cursor?, page_size?}
- ``append-block-children``            → {block_id, children}
- ``retrieve-a-block``                 → {block_id}
- ``delete-a-block``                   → {block_id}
- ``update-a-block``                   → {block_id, <block-type-object>}

Data source / database operations (v2, replaces post-database-query etc.):
- ``query-data-source``                → {data_source_id, filter?, sorts?, start_cursor?, page_size?}
- ``retrieve-a-data-source``           → {data_source_id}
- ``update-a-data-source``             → {data_source_id, title?, properties?}
- ``create-a-data-source``             → {parent, title, properties}
- ``list-data-source-templates``       → {data_source_id}
- ``retrieve-a-database``              → {database_id}   (returns data_source_id mapping)

Comment operations:
- ``list-comments``                    → {block_id, start_cursor?, page_size?}
- ``create-a-comment``                 → {parent, rich_text}

User operations:
- ``retrieve-a-user``                  → {user_id}
- ``list-all-users``                   → {start_cursor?, page_size?}

Configuration
-------------
In ``~/.config/secondbrain/config.yaml``:

    mcp_servers:
      # Remote hosted (OAuth) — enable after connecting workspace
      - name: notion_remote
        transport: streamable_http
        url: "https://mcp.notion.com/mcp"
        enabled: true
        auth_token_env: NOTION_MCP_TOKEN  # OAuth bearer token

      # Local stdio (integration token) — works headlessly
      - name: notion_local
        transport: stdio
        command: npx
        args: ["-y", "@notionhq/notion-mcp-server"]
        enabled: true
        auth_token_env: NOTION_TOKEN      # Notion integration secret
"""  # noqa: E501

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_SERVER = "notion_remote"

# ── Tool name constants (same for both remote and local servers) ──────────────

# Read-only tools (no approval required)
_TOOL_SEARCH = "notion_search"
_TOOL_RETRIEVE_PAGE = "retrieve-a-page"
_TOOL_RETRIEVE_PAGE_PROPERTY = "retrieve-a-page-property"
_TOOL_RETRIEVE_BLOCK_CHILDREN = "retrieve-block-children"
_TOOL_RETRIEVE_BLOCK = "retrieve-a-block"
_TOOL_RETRIEVE_DATA_SOURCE = "retrieve-a-data-source"
_TOOL_RETRIEVE_DATABASE = "retrieve-a-database"
_TOOL_QUERY_DATA_SOURCE = "query-data-source"
_TOOL_LIST_COMMENTS = "list-comments"
_TOOL_RETRIEVE_USER = "retrieve-a-user"
_TOOL_LIST_USERS = "list-all-users"
_TOOL_LIST_TEMPLATES = "list-data-source-templates"

# Write tools (require approval per policy)
_TOOL_UPDATE_PAGE = "update-page-properties"
_TOOL_CREATE_PAGE = "create-a-page"
_TOOL_ARCHIVE_PAGE = "archive-a-page"
_TOOL_MOVE_PAGE = "move-page"
_TOOL_APPEND_BLOCKS = "append-block-children"
_TOOL_UPDATE_BLOCK = "update-a-block"
_TOOL_DELETE_BLOCK = "delete-a-block"
_TOOL_CREATE_DATA_SOURCE = "create-a-data-source"
_TOOL_UPDATE_DATA_SOURCE = "update-a-data-source"
_TOOL_CREATE_COMMENT = "create-a-comment"

# All read tools — used for capability detection
_READ_TOOLS: frozenset[str] = frozenset(
    {
        _TOOL_SEARCH,
        _TOOL_RETRIEVE_PAGE,
        _TOOL_RETRIEVE_PAGE_PROPERTY,
        _TOOL_RETRIEVE_BLOCK_CHILDREN,
        _TOOL_RETRIEVE_BLOCK,
        _TOOL_RETRIEVE_DATA_SOURCE,
        _TOOL_RETRIEVE_DATABASE,
        _TOOL_QUERY_DATA_SOURCE,
        _TOOL_LIST_COMMENTS,
        _TOOL_RETRIEVE_USER,
        _TOOL_LIST_USERS,
        _TOOL_LIST_TEMPLATES,
    }
)


# ── Result types ──────────────────────────────────────────────────────────────


@dataclass
class NotionPage:
    """A Notion page with its content and metadata."""

    page_id: str
    title: str
    url: str
    last_edited_time: str = ""
    created_time: str = ""
    content_blocks: list[dict[str, Any]] = field(default_factory=list)
    """Raw Notion block objects from retrieve-block-children."""
    plain_text: str = ""
    """Best-effort plain-text rendering of the page content."""
    properties: dict[str, Any] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.page_id


@dataclass
class NotionDatabase:
    """A Notion database / data source with its rows."""

    database_id: str
    data_source_id: str
    title: str
    url: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    """Row objects from query-data-source."""
    schema: dict[str, Any] = field(default_factory=dict)
    """Property schema from retrieve-a-data-source."""

    def is_empty(self) -> bool:
        return not self.database_id


@dataclass
class NotionContext:
    """Structured context returned from Notion MCP for use in prompts."""

    pages: list[NotionPage] = field(default_factory=list)
    """Matching pages from search or direct retrieval."""

    databases: list[NotionDatabase] = field(default_factory=list)
    """Databases with their queried rows."""

    source: str = "notion_mcp"

    def is_empty(self) -> bool:
        return not (self.pages or self.databases)

    def to_facts_block(self) -> str:
        """Render as a plain-text block suitable for injection into a prompt."""
        lines: list[str] = []

        if self.pages:
            lines.append("[notion/pages]")
            for pg in self.pages[:8]:
                title = pg.title or pg.page_id
                url = pg.url
                edited = pg.last_edited_time[:10] if pg.last_edited_time else ""
                lines.append(
                    f"  • {title}"
                    + (f"  ({edited})" if edited else "")
                    + (f"  {url}" if url else "")
                )
                if pg.plain_text:
                    # First 400 chars of content
                    snippet = pg.plain_text[:400].replace("\n", " ").strip()
                    if snippet:
                        lines.append(f"    {snippet}")

        if self.databases:
            lines.append("\n[notion/databases]")
            for db in self.databases[:4]:
                title = db.title or db.database_id
                lines.append(f"  • {title} ({len(db.rows)} rows)")
                for row in db.rows[:5]:
                    row_title = _extract_row_title(row)
                    if row_title:
                        lines.append(f"    - {row_title}")

        return "\n".join(lines)


# ── Client ────────────────────────────────────────────────────────────────────


class NotionMCPClient:
    """Thin client around MCPHost for Notion workspace context.

    Supports both the hosted remote server (``notion_remote``) via OAuth and
    the local stdio server (``notion_local``) via integration token. Both expose
    the same tool names, so no auto-detection branching is needed.

    All failures are silently swallowed so the caller still works from vault
    data alone when Notion is unavailable.

    Example::

        client = build_notion_mcp_client(settings, server_name="notion_remote")
        ctx = client.fetch_context("Q3 roadmap")
        print(ctx.to_facts_block())
    """

    def __init__(
        self,
        host: Any,  # brain.adapters.mcp.host.MCPHost
        *,
        server_name: str = _DEFAULT_SERVER,
    ):
        self._host = host
        self._server = server_name
        self._available_tools: set[str] | None = None

    # ── Public API ────────────────────────────────────────────────────────────

    def fetch_context(
        self,
        query: str,
        *,
        filter_type: str | None = None,
        max_pages: int = 5,
        include_content: bool = True,
    ) -> NotionContext:
        """Search Notion and return structured context for the given query.

        Args:
            query: Free-text search query.
            filter_type: Restrict to ``"page"`` or ``"database"`` (None = both).
            max_pages: Maximum pages to fetch content for.
            include_content: Whether to fetch block children for each page.

        Returns:
            :class:`NotionContext` with pages and databases.
        """
        pages: list[NotionPage] = []
        databases: list[NotionDatabase] = []

        try:
            results = self._search(query, filter_type=filter_type)
        except Exception as exc:
            logger.warning("notion_mcp: search failed: %s", exc)
            return NotionContext(source=self._server)

        for item in results[:max_pages]:
            obj_type = item.get("object", "")
            if obj_type == "page":
                page = self._coerce_page(item)
                if include_content and page.page_id:
                    page.plain_text = self._get_plain_text(page.page_id)
                pages.append(page)
            elif obj_type == "database":
                db = self._coerce_database_meta(item)
                databases.append(db)

        return NotionContext(pages=pages, databases=databases, source=self._server)

    def search(self, query: str, *, filter_type: str | None = None) -> list[dict[str, Any]]:
        """Raw search returning Notion API result objects."""
        return self._search(query, filter_type=filter_type)

    def get_page(self, page_id: str, *, include_content: bool = True) -> NotionPage:
        """Retrieve a single Notion page by ID with optional block content."""
        raw = self._call(_TOOL_RETRIEVE_PAGE, {"page_id": page_id})
        if not raw:
            return NotionPage(page_id=page_id, title="", url="")
        page = self._coerce_page(raw)
        if include_content:
            page.plain_text = self._get_plain_text(page_id)
        return page

    def query_database(
        self,
        data_source_id: str,
        *,
        filter: dict[str, Any] | None = None,
        sorts: list[dict[str, Any]] | None = None,
        page_size: int = 20,
    ) -> list[dict[str, Any]]:
        """Query a Notion database using ``query-data-source``.

        Args:
            data_source_id: The data_source_id (from retrieve-a-database or
                retrieve-a-data-source).
            filter: Optional Notion filter object.
            sorts: Optional list of sort objects.
            page_size: Max rows to return (1-100).

        Returns:
            List of Notion page/row objects.
        """
        params: dict[str, Any] = {
            "data_source_id": data_source_id,
            "page_size": min(max(page_size, 1), 100),
        }
        if filter:
            params["filter"] = filter
        if sorts:
            params["sorts"] = sorts

        result = self._call(_TOOL_QUERY_DATA_SOURCE, params)
        if not result:
            return []
        return list(result.get("results") or [])

    def get_database_schema(self, data_source_id: str) -> dict[str, Any]:
        """Retrieve schema for a data source (database)."""
        return self._call(_TOOL_RETRIEVE_DATA_SOURCE, {"data_source_id": data_source_id}) or {}

    def get_block_children(self, block_id: str, *, page_size: int = 100) -> list[dict[str, Any]]:
        """Retrieve the direct children blocks of a page or block."""
        result = self._call(
            _TOOL_RETRIEVE_BLOCK_CHILDREN,
            {"block_id": block_id, "page_size": min(page_size, 100)},
        )
        if not result:
            return []
        return list(result.get("results") or [])

    def list_users(self) -> list[dict[str, Any]]:
        """List all users in the Notion workspace."""
        result = self._call(_TOOL_LIST_USERS, {})
        if not result:
            return []
        return list(result.get("results") or [])

    def available_tools(self) -> set[str]:
        """Return the set of tool names available on the configured server."""
        if self._available_tools is None:
            try:
                tools_by_server = self._host.list_tools(self._server)
                tool_list = tools_by_server.get(self._server, [])
                self._available_tools = {t.name for t in tool_list}
            except Exception as exc:
                logger.warning("notion_mcp: could not list tools: %s", exc)
                self._available_tools = set()
        return self._available_tools

    def is_available(self) -> bool:
        """Return True if the server has at least the search tool available."""
        return _TOOL_SEARCH in self.available_tools()

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _search(self, query: str, *, filter_type: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": query}
        if filter_type in ("page", "database"):
            params["filter"] = {"value": filter_type, "property": "object"}
        result = self._call(_TOOL_SEARCH, params)
        if not result:
            return []
        return list(result.get("results") or [])

    def _get_plain_text(self, page_id: str) -> str:
        """Fetch block children and convert to plain text."""
        try:
            blocks = self.get_block_children(page_id, page_size=50)
            return _blocks_to_plain_text(blocks)
        except Exception as exc:
            logger.debug("notion_mcp: could not get content for %s: %s", page_id, exc)
            return ""

    def _call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """Call a Notion MCP tool and return the result dict, or None on failure."""
        try:
            result = self._host.call_tool(self._server, tool_name, arguments)
            if not result.ok:
                logger.warning(
                    "notion_mcp: tool %r failed [%s]: %s",
                    tool_name,
                    result.error_code,
                    result.error_message,
                )
                return None
            return result.output or {}
        except Exception as exc:
            logger.warning("notion_mcp: tool %r raised: %s", tool_name, exc)
            return None

    @staticmethod
    def _coerce_page(raw: dict[str, Any]) -> NotionPage:
        return NotionPage(
            page_id=str(raw.get("id", "")),
            title=_extract_page_title(raw),
            url=str(raw.get("url", "")),
            last_edited_time=str(raw.get("last_edited_time", "")),
            created_time=str(raw.get("created_time", "")),
            properties=dict(raw.get("properties") or {}),
        )

    @staticmethod
    def _coerce_database_meta(raw: dict[str, Any]) -> NotionDatabase:
        title_parts = raw.get("title") or []
        title = "".join(
            part.get("plain_text", "") for part in title_parts if isinstance(part, dict)
        )
        return NotionDatabase(
            database_id=str(raw.get("id", "")),
            data_source_id=str(raw.get("data_source_id", "")),
            title=title,
            url=str(raw.get("url", "")),
        )


def build_notion_mcp_client(
    settings: Any, *, server_name: str = _DEFAULT_SERVER
) -> NotionMCPClient | None:
    """Build a settings-backed Notion MCP client for a configured MCP server."""

    try:
        from brain.mcp.client import build_mcp_host
        from brain.mcp.registry import MCPServerRegistry

        registry = MCPServerRegistry.from_settings(settings)
        server = registry.get(server_name)
        if server is None:
            logger.debug("notion_mcp: no config entry for server %r", server_name)
            return None
        if not server.enabled:
            logger.debug("notion_mcp: server %r is disabled", server_name)
            return None
        if not server.url and not server.command:
            logger.debug("notion_mcp: server %r has no MCP endpoint configured", server_name)
            return None
        host = build_mcp_host(settings, server_ids=[server_name])
        return NotionMCPClient(host, server_name=server_name)
    except Exception as exc:
        logger.debug("notion_mcp: client construction failed (non-fatal): %s", exc)
        return None


# ── Module-level helpers ──────────────────────────────────────────────────────


def _extract_page_title(page: dict[str, Any]) -> str:
    """Extract the title string from a Notion page object."""
    props = page.get("properties") or {}
    # Try common title property names
    for key in ("Name", "title", "Title", "Page"):
        prop = props.get(key)
        if not prop:
            continue
        if isinstance(prop, dict) and prop.get("type") == "title":
            rich_text = prop.get("title") or []
            text = "".join(
                part.get("plain_text", "") for part in rich_text if isinstance(part, dict)
            )
            if text:
                return text
    # Fallback: scan all properties for type=title
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            rich_text = prop.get("title") or []
            text = "".join(
                part.get("plain_text", "") for part in rich_text if isinstance(part, dict)
            )
            if text:
                return text
    return ""


def _extract_row_title(row: dict[str, Any]) -> str:
    """Extract display title from a database row."""
    return _extract_page_title(row)


def _blocks_to_plain_text(blocks: list[dict[str, Any]], *, depth: int = 0) -> str:
    """Convert a list of Notion block objects to readable plain text."""
    lines: list[str] = []
    indent = "  " * depth
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type", "")
        block_data = block.get(block_type) or {}

        rich_text = block_data.get("rich_text") or []
        text = "".join(part.get("plain_text", "") for part in rich_text if isinstance(part, dict))

        if block_type == "paragraph":
            if text:
                lines.append(f"{indent}{text}")
        elif block_type in ("heading_1", "heading_2", "heading_3"):
            if text:
                hashes = {"heading_1": "#", "heading_2": "##", "heading_3": "###"}[block_type]
                lines.append(f"{indent}{hashes} {text}")
        elif block_type == "bulleted_list_item":
            lines.append(f"{indent}• {text}")
        elif block_type == "numbered_list_item":
            lines.append(f"{indent}1. {text}")
        elif block_type == "to_do":
            checked = block_data.get("checked", False)
            mark = "[x]" if checked else "[ ]"
            lines.append(f"{indent}{mark} {text}")
        elif block_type == "code":
            language = block_data.get("language", "")
            lines.append(f"{indent}```{language}")
            lines.append(f"{indent}{text}")
            lines.append(f"{indent}```")
        elif block_type == "quote":
            lines.append(f"{indent}> {text}")
        elif block_type == "callout":
            emoji = (block_data.get("icon") or {}).get("emoji", "")
            lines.append(f"{indent}{emoji} {text}".strip())
        elif block_type == "divider":
            lines.append(f"{indent}---")
        elif block_type == "toggle":
            lines.append(f"{indent}▶ {text}")
        elif block_type == "child_page":
            child_title = block_data.get("title", "")
            lines.append(f"{indent}[page: {child_title}]")
        elif block_type == "child_database":
            db_title = block_data.get("title", "")
            lines.append(f"{indent}[database: {db_title}]")
        elif block_type == "bookmark":
            url = block_data.get("url", "")
            lines.append(f"{indent}[bookmark: {url}]")

        # Recurse into children if present (already-fetched nested blocks)
        children = block.get("children") or []
        if children:
            lines.append(_blocks_to_plain_text(children, depth=depth + 1))

    return "\n".join(line for line in lines if line)
