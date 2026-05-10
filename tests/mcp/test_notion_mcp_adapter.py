"""Tests for brain.adapters.mcp.notion — Notion MCP client adapter."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from brain.config import get_settings
from brain.adapters.mcp.models import MCPCallResult, MCPTool
from brain.adapters.mcp.notion import (
    NotionContext,
    NotionDatabase,
    NotionMCPClient,
    NotionPage,
    build_notion_mcp_client,
    _TOOL_LIST_USERS,
    _TOOL_QUERY_DATA_SOURCE,
    _TOOL_RETRIEVE_BLOCK_CHILDREN,
    _TOOL_RETRIEVE_DATA_SOURCE,
    _TOOL_RETRIEVE_PAGE,
    _TOOL_SEARCH,
    _blocks_to_plain_text,
    _extract_page_title,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────


def _make_rich_text(text: str) -> list[dict]:
    return [{"type": "text", "plain_text": text, "text": {"content": text}}]


def _make_page(
    page_id: str = "page-abc",
    title: str = "My Page",
    url: str = "https://notion.so/page-abc",
    last_edited: str = "2026-03-01T10:00:00.000Z",
) -> dict:
    return {
        "object": "page",
        "id": page_id,
        "url": url,
        "last_edited_time": last_edited,
        "created_time": "2026-01-01T00:00:00.000Z",
        "properties": {
            "Name": {
                "type": "title",
                "title": _make_rich_text(title),
            }
        },
    }


def _make_database(
    db_id: str = "db-xyz",
    data_source_id: str = "ds-xyz",
    title: str = "My Database",
    url: str = "https://notion.so/db-xyz",
) -> dict:
    return {
        "object": "database",
        "id": db_id,
        "data_source_id": data_source_id,
        "url": url,
        "title": _make_rich_text(title),
    }


def _make_block(block_type: str, text: str, **extra: Any) -> dict:
    data = {"rich_text": _make_rich_text(text)}
    data.update(extra)
    return {"type": block_type, block_type: data}


def _make_host(
    search_results: list[dict] | None = None,
    page_result: dict | None = None,
    blocks_result: list[dict] | None = None,
    query_result: list[dict] | None = None,
    data_source_result: dict | None = None,
    tool_names: list[str] | None = None,
    call_ok: bool = True,
) -> MagicMock:
    """Build a MagicMock MCPHost wired to return the given results."""
    host = MagicMock()

    if tool_names is None:
        tool_names = [
            _TOOL_SEARCH,
            _TOOL_RETRIEVE_PAGE,
            _TOOL_RETRIEVE_BLOCK_CHILDREN,
            _TOOL_QUERY_DATA_SOURCE,
            _TOOL_RETRIEVE_DATA_SOURCE,
            _TOOL_LIST_USERS,
        ]
    host.list_tools.return_value = {"notion_remote": [MCPTool(name=n) for n in tool_names]}

    def _call_tool(server: str, tool: str, args: dict) -> MCPCallResult:
        if not call_ok:
            return MCPCallResult(ok=False, error_code="FAIL", error_message="error")

        if tool == _TOOL_SEARCH:
            return MCPCallResult(ok=True, output={"results": search_results or []})
        if tool == _TOOL_RETRIEVE_PAGE:
            return MCPCallResult(ok=True, output=page_result or {})
        if tool == _TOOL_RETRIEVE_BLOCK_CHILDREN:
            return MCPCallResult(ok=True, output={"results": blocks_result or []})
        if tool == _TOOL_QUERY_DATA_SOURCE:
            return MCPCallResult(ok=True, output={"results": query_result or []})
        if tool == _TOOL_RETRIEVE_DATA_SOURCE:
            return MCPCallResult(ok=True, output=data_source_result or {})
        if tool == _TOOL_LIST_USERS:
            return MCPCallResult(ok=True, output={"results": []})
        return MCPCallResult(ok=True, output={})

    host.call_tool.side_effect = _call_tool
    return host


# ── _extract_page_title ───────────────────────────────────────────────────────


class TestExtractPageTitle:
    def test_name_property(self):
        page = _make_page(title="Hello World")
        assert _extract_page_title(page) == "Hello World"

    def test_title_property_key(self):
        page = {
            "object": "page",
            "id": "x",
            "properties": {"title": {"type": "title", "title": _make_rich_text("From title key")}},
        }
        assert _extract_page_title(page) == "From title key"

    def test_fallback_scan(self):
        page = {
            "object": "page",
            "id": "x",
            "properties": {"CustomKey": {"type": "title", "title": _make_rich_text("Scanned")}},
        }
        assert _extract_page_title(page) == "Scanned"

    def test_empty_properties(self):
        assert _extract_page_title({"object": "page", "id": "x", "properties": {}}) == ""

    def test_missing_properties(self):
        assert _extract_page_title({"object": "page", "id": "x"}) == ""

    def test_multi_rich_text(self):
        page = {
            "object": "page",
            "id": "x",
            "properties": {
                "Name": {
                    "type": "title",
                    "title": [
                        {"plain_text": "Hello "},
                        {"plain_text": "World"},
                    ],
                }
            },
        }
        assert _extract_page_title(page) == "Hello World"


# ── _blocks_to_plain_text ─────────────────────────────────────────────────────


class TestBlocksToPlainText:
    def test_paragraph(self):
        blocks = [_make_block("paragraph", "Just a paragraph")]
        assert "Just a paragraph" in _blocks_to_plain_text(blocks)

    def test_heading_1(self):
        blocks = [_make_block("heading_1", "Big Heading")]
        result = _blocks_to_plain_text(blocks)
        assert "# Big Heading" in result

    def test_heading_2(self):
        blocks = [_make_block("heading_2", "Sub Heading")]
        assert "## Sub Heading" in _blocks_to_plain_text(blocks)

    def test_heading_3(self):
        blocks = [_make_block("heading_3", "Small")]
        assert "### Small" in _blocks_to_plain_text(blocks)

    def test_bulleted_list(self):
        blocks = [_make_block("bulleted_list_item", "Item one")]
        assert "• Item one" in _blocks_to_plain_text(blocks)

    def test_numbered_list(self):
        blocks = [_make_block("numbered_list_item", "First")]
        assert "1. First" in _blocks_to_plain_text(blocks)

    def test_todo_unchecked(self):
        block = {
            "type": "to_do",
            "to_do": {"rich_text": _make_rich_text("Do it"), "checked": False},
        }
        assert "[ ] Do it" in _blocks_to_plain_text([block])

    def test_todo_checked(self):
        block = {"type": "to_do", "to_do": {"rich_text": _make_rich_text("Done"), "checked": True}}
        assert "[x] Done" in _blocks_to_plain_text([block])

    def test_code_block(self):
        block = {
            "type": "code",
            "code": {"rich_text": _make_rich_text("x = 1"), "language": "python"},
        }
        result = _blocks_to_plain_text([block])
        assert "```python" in result
        assert "x = 1" in result

    def test_quote(self):
        blocks = [_make_block("quote", "A wise saying")]
        assert "> A wise saying" in _blocks_to_plain_text(blocks)

    def test_divider(self):
        blocks = [{"type": "divider", "divider": {}}]
        assert "---" in _blocks_to_plain_text(blocks)

    def test_toggle(self):
        blocks = [_make_block("toggle", "Click to expand")]
        assert "▶ Click to expand" in _blocks_to_plain_text(blocks)

    def test_child_page(self):
        blocks = [{"type": "child_page", "child_page": {"title": "Sub Page"}}]
        assert "[page: Sub Page]" in _blocks_to_plain_text(blocks)

    def test_child_database(self):
        blocks = [{"type": "child_database", "child_database": {"title": "My DB"}}]
        assert "[database: My DB]" in _blocks_to_plain_text(blocks)

    def test_nested_children(self):
        child = _make_block("paragraph", "Nested")
        parent = _make_block("toggle", "Parent")
        parent["children"] = [child]
        result = _blocks_to_plain_text([parent])
        assert "Parent" in result
        assert "Nested" in result

    def test_empty_blocks(self):
        assert _blocks_to_plain_text([]) == ""

    def test_empty_text_blocks_skipped(self):
        block = {"type": "paragraph", "paragraph": {"rich_text": []}}
        result = _blocks_to_plain_text([block])
        assert result == ""

    def test_mixed_blocks(self):
        blocks = [
            _make_block("heading_1", "Title"),
            _make_block("paragraph", "Body text"),
            _make_block("bulleted_list_item", "Point A"),
        ]
        result = _blocks_to_plain_text(blocks)
        assert "# Title" in result
        assert "Body text" in result
        assert "• Point A" in result


# ── NotionContext ─────────────────────────────────────────────────────────────


class TestNotionContext:
    def test_is_empty_true(self):
        assert NotionContext().is_empty()

    def test_is_empty_false_pages(self):
        ctx = NotionContext(pages=[NotionPage(page_id="x", title="T", url="")])
        assert not ctx.is_empty()

    def test_is_empty_false_databases(self):
        ctx = NotionContext(
            databases=[NotionDatabase(database_id="d", data_source_id="s", title="T", url="")]
        )
        assert not ctx.is_empty()

    def test_to_facts_block_pages(self):
        page = NotionPage(
            page_id="p1",
            title="Q3 Roadmap",
            url="https://notion.so/p1",
            last_edited_time="2026-03-15T12:00:00.000Z",
            plain_text="Key initiative: launch product X.",
        )
        ctx = NotionContext(pages=[page])
        block = ctx.to_facts_block()
        assert "Q3 Roadmap" in block
        assert "launch product X" in block
        assert "2026-03-15" in block

    def test_to_facts_block_database_rows(self):
        db = NotionDatabase(
            database_id="db1",
            data_source_id="ds1",
            title="Tasks",
            url="https://notion.so/db1",
            rows=[_make_page(page_id="r1", title="Task Alpha")],
        )
        ctx = NotionContext(databases=[db])
        block = ctx.to_facts_block()
        assert "Tasks" in block
        assert "Task Alpha" in block

    def test_to_facts_block_empty(self):
        assert NotionContext().to_facts_block() == ""

    def test_to_facts_block_truncates_content(self):
        long_text = "x" * 1000
        page = NotionPage(page_id="p", title="T", url="", plain_text=long_text)
        ctx = NotionContext(pages=[page])
        block = ctx.to_facts_block()
        # Plain text is capped at 400 chars in snippet
        assert len(block) < len(long_text)


# ── NotionMCPClient ───────────────────────────────────────────────────────────


class TestNotionMCPClientAvailability:
    def test_is_available_true(self):
        host = _make_host(tool_names=[_TOOL_SEARCH, _TOOL_RETRIEVE_PAGE])
        client = NotionMCPClient(host)
        assert client.is_available()

    def test_is_available_false_when_search_missing(self):
        host = _make_host(tool_names=[_TOOL_RETRIEVE_PAGE])
        client = NotionMCPClient(host)
        assert not client.is_available()

    def test_available_tools_cached(self):
        host = _make_host()
        client = NotionMCPClient(host)
        client.available_tools()
        client.available_tools()
        host.list_tools.assert_called_once()

    def test_is_available_host_exception(self):
        host = MagicMock()
        host.list_tools.side_effect = RuntimeError("server down")
        client = NotionMCPClient(host)
        assert not client.is_available()


class TestBuildNotionMCPClient:
    def test_build_from_settings_for_remote_server(self, test_env, monkeypatch):
        _ = test_env
        settings = get_settings()
        settings.control_plane.mcp_servers = [
            {
                "name": "notion_remote",
                "transport": "remote_http",
                "url": "https://mcp.notion.com/mcp",
                "enabled": True,
            }
        ]
        fake_host = MagicMock()
        monkeypatch.setattr("brain.mcp.client.build_mcp_host", lambda *args, **kwargs: fake_host)

        client = build_notion_mcp_client(settings, server_name="notion_remote")

        assert isinstance(client, NotionMCPClient)
        assert client is not None
        assert client._host is fake_host

    def test_build_from_settings_returns_none_for_disabled_server(self, test_env):
        _ = test_env
        settings = get_settings()
        settings.control_plane.mcp_servers = [
            {
                "name": "notion_remote",
                "transport": "remote_http",
                "url": "https://mcp.notion.com/mcp",
                "enabled": False,
            }
        ]

        assert build_notion_mcp_client(settings, server_name="notion_remote") is None

    def test_build_from_settings_supports_stdio_server(self, test_env, monkeypatch):
        _ = test_env
        settings = get_settings()
        settings.control_plane.mcp_servers = [
            {
                "name": "notion_local",
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "@notionhq/notion-mcp-server"],
                "enabled": True,
            }
        ]
        fake_host = MagicMock()
        monkeypatch.setattr("brain.mcp.client.build_mcp_host", lambda *args, **kwargs: fake_host)

        client = build_notion_mcp_client(settings, server_name="notion_local")

        assert isinstance(client, NotionMCPClient)
        assert client is not None
        assert client._host is fake_host


class TestNotionMCPClientSearch:
    def test_search_returns_pages(self):
        page = _make_page()
        host = _make_host(search_results=[page])
        client = NotionMCPClient(host)
        results = client.search("roadmap")
        assert len(results) == 1
        assert results[0]["id"] == "page-abc"

    def test_search_with_filter_type(self):
        host = _make_host(search_results=[])
        client = NotionMCPClient(host)
        client.search("tasks", filter_type="database")
        call_args = host.call_tool.call_args
        assert call_args[0][1] == _TOOL_SEARCH
        params = call_args[0][2]
        assert params["filter"] == {"value": "database", "property": "object"}

    def test_search_filter_page(self):
        host = _make_host(search_results=[])
        client = NotionMCPClient(host)
        client.search("notes", filter_type="page")
        params = host.call_tool.call_args[0][2]
        assert params["filter"]["value"] == "page"

    def test_search_no_filter(self):
        host = _make_host(search_results=[])
        client = NotionMCPClient(host)
        client.search("notes")
        params = host.call_tool.call_args[0][2]
        assert "filter" not in params

    def test_search_failure_returns_empty(self):
        host = _make_host(call_ok=False)
        client = NotionMCPClient(host)
        results = client.search("anything")
        assert results == []

    def test_search_host_exception_returns_empty(self):
        host = MagicMock()
        host.call_tool.side_effect = RuntimeError("network error")
        host.list_tools.return_value = {"notion_remote": []}
        client = NotionMCPClient(host)
        results = client.search("anything")
        assert results == []


class TestNotionMCPClientFetchContext:
    def test_fetch_context_with_pages(self):
        page = _make_page(title="Sprint Notes")
        blocks = [_make_block("paragraph", "We shipped feature X")]
        host = _make_host(search_results=[page], blocks_result=blocks)
        client = NotionMCPClient(host)
        ctx = client.fetch_context("sprint")
        assert len(ctx.pages) == 1
        assert ctx.pages[0].title == "Sprint Notes"
        assert "shipped feature X" in ctx.pages[0].plain_text

    def test_fetch_context_with_database(self):
        db = _make_database(title="Projects DB")
        host = _make_host(search_results=[db])
        client = NotionMCPClient(host)
        ctx = client.fetch_context("projects")
        assert len(ctx.databases) == 1
        assert ctx.databases[0].title == "Projects DB"

    def test_fetch_context_no_content(self):
        page = _make_page()
        host = _make_host(search_results=[page], blocks_result=[])
        client = NotionMCPClient(host)
        ctx = client.fetch_context("q", include_content=False)
        assert ctx.pages[0].plain_text == ""

    def test_fetch_context_respects_max_pages(self):
        pages = [_make_page(page_id=f"p{i}", title=f"Page {i}") for i in range(10)]
        host = _make_host(search_results=pages)
        client = NotionMCPClient(host)
        ctx = client.fetch_context("q", max_pages=3)
        assert len(ctx.pages) == 3

    def test_fetch_context_empty_search(self):
        host = _make_host(search_results=[])
        client = NotionMCPClient(host)
        ctx = client.fetch_context("nothing")
        assert ctx.is_empty()

    def test_fetch_context_search_error_returns_empty(self):
        host = _make_host(call_ok=False)
        client = NotionMCPClient(host)
        ctx = client.fetch_context("q")
        assert ctx.is_empty()

    def test_fetch_context_source_name(self):
        host = _make_host(search_results=[])
        client = NotionMCPClient(host, server_name="notion_local")
        ctx = client.fetch_context("q")
        assert ctx.source == "notion_local"


class TestNotionMCPClientGetPage:
    def test_get_page_success(self):
        raw = _make_page(page_id="page-1", title="My Page")
        blocks = [_make_block("paragraph", "Page content here")]
        host = _make_host(page_result=raw, blocks_result=blocks)
        client = NotionMCPClient(host)
        page = client.get_page("page-1")
        assert page.page_id == "page-1"
        assert page.title == "My Page"
        assert "Page content here" in page.plain_text

    def test_get_page_no_content(self):
        raw = _make_page(page_id="page-1")
        host = _make_host(page_result=raw)
        client = NotionMCPClient(host)
        page = client.get_page("page-1", include_content=False)
        assert page.plain_text == ""

    def test_get_page_failure_returns_empty(self):
        host = _make_host(call_ok=False)
        client = NotionMCPClient(host)
        page = client.get_page("missing-id")
        assert page.page_id == "missing-id"
        assert page.title == ""


class TestNotionMCPClientQueryDatabase:
    def test_query_database(self):
        rows = [_make_page(page_id="row-1", title="Task 1")]
        host = _make_host(query_result=rows)
        client = NotionMCPClient(host)
        results = client.query_database("ds-abc")
        assert len(results) == 1
        assert results[0]["id"] == "row-1"

    def test_query_database_with_filter(self):
        host = _make_host(query_result=[])
        client = NotionMCPClient(host)
        f = {"property": "Status", "select": {"equals": "Done"}}
        client.query_database("ds-abc", filter=f)
        params = host.call_tool.call_args[0][2]
        assert params["filter"] == f

    def test_query_database_with_sorts(self):
        host = _make_host(query_result=[])
        client = NotionMCPClient(host)
        sorts = [{"property": "Due", "direction": "ascending"}]
        client.query_database("ds-abc", sorts=sorts)
        params = host.call_tool.call_args[0][2]
        assert params["sorts"] == sorts

    def test_query_database_page_size_capped(self):
        host = _make_host(query_result=[])
        client = NotionMCPClient(host)
        client.query_database("ds-abc", page_size=200)
        params = host.call_tool.call_args[0][2]
        assert params["page_size"] == 100

    def test_query_database_page_size_min(self):
        host = _make_host(query_result=[])
        client = NotionMCPClient(host)
        client.query_database("ds-abc", page_size=0)
        params = host.call_tool.call_args[0][2]
        assert params["page_size"] == 1

    def test_query_database_failure_returns_empty(self):
        host = _make_host(call_ok=False)
        client = NotionMCPClient(host)
        assert client.query_database("ds-abc") == []


class TestNotionMCPClientGetBlockChildren:
    def test_get_block_children(self):
        blocks = [_make_block("paragraph", "Hello")]
        host = _make_host(blocks_result=blocks)
        client = NotionMCPClient(host)
        result = client.get_block_children("block-id")
        assert len(result) == 1

    def test_get_block_children_failure_returns_empty(self):
        host = _make_host(call_ok=False)
        client = NotionMCPClient(host)
        assert client.get_block_children("block-id") == []


class TestNotionMCPClientListUsers:
    def test_list_users_empty(self):
        host = _make_host()
        client = NotionMCPClient(host)
        assert client.list_users() == []

    def test_list_users_failure_returns_empty(self):
        host = _make_host(call_ok=False)
        client = NotionMCPClient(host)
        assert client.list_users() == []


class TestNotionMCPClientGetDatabaseSchema:
    def test_get_database_schema(self):
        schema = {"id": "ds-1", "properties": {"Name": {"type": "title"}}}
        host = _make_host(data_source_result=schema)
        client = NotionMCPClient(host)
        result = client.get_database_schema("ds-1")
        assert result["id"] == "ds-1"

    def test_get_database_schema_failure(self):
        host = _make_host(call_ok=False)
        client = NotionMCPClient(host)
        assert client.get_database_schema("ds-1") == {}


# ── Integration: full fetch_context flow ──────────────────────────────────────


class TestNotionMCPIntegration:
    def test_full_context_to_facts_block(self):
        """End-to-end: search → pages → content → facts block."""
        page = _make_page(title="Product Vision", last_edited="2026-03-20T09:00:00.000Z")
        blocks = [
            _make_block("heading_1", "Vision"),
            _make_block("paragraph", "Build the best second brain."),
            _make_block("bulleted_list_item", "Fast"),
            _make_block("bulleted_list_item", "Local-first"),
        ]
        host = _make_host(search_results=[page], blocks_result=blocks)
        client = NotionMCPClient(host)
        ctx = client.fetch_context("product")
        block = ctx.to_facts_block()

        assert "Product Vision" in block
        assert "Build the best second brain" in block

    def test_mixed_pages_and_databases(self):
        page = _make_page(title="Meeting Notes")
        db = _make_database(title="Action Items")
        host = _make_host(search_results=[page, db])
        client = NotionMCPClient(host)
        ctx = client.fetch_context("meeting")
        assert len(ctx.pages) == 1
        assert len(ctx.databases) == 1
        block = ctx.to_facts_block()
        assert "Meeting Notes" in block
        assert "Action Items" in block
