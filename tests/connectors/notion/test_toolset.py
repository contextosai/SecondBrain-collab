"""Tests for brain.agent.toolsets.notion_ext — Notion chat-REPL tools."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_registry(*, notion_enabled: bool = True, notion_write_enabled: bool = True):
    """Build a minimal mock AgentToolRegistry."""
    registry = MagicMock()
    registry.tools = {}
    registry._write_tools = set()
    registry.settings.integrations.notion_enabled = notion_enabled
    registry.settings.integrations.notion_write_enabled = notion_write_enabled
    registry.settings.paths.state_dir = "/tmp/test_notion_toolset"
    return registry


def _make_client(search_result=None, page=None, blocks=None, db_result=None):
    """Build a mock NotionRESTClient."""
    client = MagicMock()
    client.search.return_value = search_result or {"results": [], "has_more": False}
    client.get_page.return_value = page or {
        "id": "page-1",
        "url": "https://notion.so/page-1",
        "last_edited_time": "2024-01-01T00:00:00.000Z",
        "properties": {
            "title": {
                "type": "title",
                "title": [{"plain_text": "Test Page"}],
            }
        },
    }
    client.get_block_children.return_value = blocks or []
    client.query_data_source.return_value = db_result or {"results": [], "has_more": False}
    client.create_comment.return_value = {"id": "comment-1"}
    return client


def _page_obj(page_id: str, title: str) -> dict:
    return {
        "id": page_id,
        "object": "page",
        "url": f"https://notion.so/{page_id}",
        "last_edited_time": "2024-01-01T00:00:00.000Z",
        "properties": {
            "title": {
                "type": "title",
                "title": [{"plain_text": title}],
            }
        },
    }


# ── Registration ───────────────────────────────────────────────────────────────


class TestRegisterNotionTools:
    def test_registers_all_five_tools(self):
        from brain.agent.toolsets.notion_ext import register_notion_tools

        registry = _make_registry()
        register_notion_tools(registry)
        for name in [
            "notion_search",
            "notion_get_page",
            "notion_query_database",
            "notion_push_page",
            "notion_add_comment",
        ]:
            assert name in registry.tools, f"{name} not registered"

    def test_write_tools_marked(self):
        from brain.agent.toolsets.notion_ext import register_notion_tools

        registry = _make_registry()
        register_notion_tools(registry)
        assert "notion_push_page" in registry._write_tools
        assert "notion_add_comment" in registry._write_tools

    def test_read_tools_not_marked_as_write(self):
        from brain.agent.toolsets.notion_ext import register_notion_tools

        registry = _make_registry()
        register_notion_tools(registry)
        assert "notion_search" not in registry._write_tools
        assert "notion_get_page" not in registry._write_tools
        assert "notion_query_database" not in registry._write_tools


# ── notion_search ──────────────────────────────────────────────────────────────


class TestNotionSearch:
    def _call(self, args, *, search_result=None):
        from brain.agent.toolsets.notion_ext import _notion_search

        registry = _make_registry()
        client = _make_client(search_result=search_result)
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            return _notion_search(registry, args)

    def test_returns_results(self):
        pages = [_page_obj("p1", "Alpha"), _page_obj("p2", "Beta")]
        result = self._call({"query": "alpha"}, search_result={"results": pages})
        assert result["count"] == 2
        assert result["results"][0]["title"] == "Alpha"
        assert result["results"][1]["id"] == "p2"

    def test_empty_query_returns_error(self):
        result = self._call({"query": ""})
        assert "error" in result

    def test_missing_query_returns_error(self):
        result = self._call({})
        assert "error" in result

    def test_limit_respected(self):
        pages = [_page_obj(f"p{i}", f"Page {i}") for i in range(10)]
        result = self._call(
            {"query": "page", "limit": 3},
            search_result={"results": pages},
        )
        assert result["count"] == 3

    def test_filter_type_page_passed(self):
        from brain.agent.toolsets.notion_ext import _notion_search

        registry = _make_registry()
        client = _make_client(search_result={"results": []})
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            _notion_search(registry, {"query": "test", "filter_type": "page"})
        call_kwargs = client.search.call_args.kwargs
        assert call_kwargs["filter"] == {"value": "page", "property": "object"}

    def test_no_filter_type_passes_none(self):
        from brain.agent.toolsets.notion_ext import _notion_search

        registry = _make_registry()
        client = _make_client(search_result={"results": []})
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            _notion_search(registry, {"query": "test"})
        call_kwargs = client.search.call_args.kwargs
        assert call_kwargs["filter"] is None

    def test_client_error_returns_error_dict(self):
        from brain.agent.toolsets.notion_ext import _notion_search

        registry = _make_registry()
        client = _make_client()
        client.search.side_effect = RuntimeError("network fail")
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            result = _notion_search(registry, {"query": "test"})
        assert "error" in result
        assert "network fail" in result["error"]


# ── notion_get_page ────────────────────────────────────────────────────────────


class TestNotionGetPage:
    def _call(self, args, *, page=None, blocks=None):
        from brain.agent.toolsets.notion_ext import _notion_get_page

        registry = _make_registry()
        client = _make_client(page=page, blocks=blocks)
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            return _notion_get_page(registry, args)

    def test_returns_title_and_content(self):
        page = _page_obj("abc123", "My Page")
        result = self._call({"page_id": "abc123"}, page=page)
        assert result["title"] == "My Page"
        assert result["id"] == "abc123"
        assert "content_md" in result

    def test_missing_page_id_returns_error(self):
        result = self._call({})
        assert "error" in result

    def test_blocks_converted_to_markdown(self):
        page = _page_obj("p1", "Doc")
        blocks = [
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"plain_text": "Hello world", "annotations": {}}]},
            }
        ]
        result = self._call({"page_id": "p1"}, page=page, blocks=blocks)
        assert "Hello world" in result["content_md"]

    def test_client_error_returns_error_dict(self):
        from brain.agent.toolsets.notion_ext import _notion_get_page

        registry = _make_registry()
        client = _make_client()
        client.get_page.side_effect = RuntimeError("not found")
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            result = _notion_get_page(registry, {"page_id": "bad-id"})
        assert "error" in result


# ── notion_query_database ──────────────────────────────────────────────────────


class TestNotionQueryDatabase:
    def _call(self, args, *, db_result=None):
        from brain.agent.toolsets.notion_ext import _notion_query_database

        registry = _make_registry()
        client = _make_client(db_result=db_result)
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            return _notion_query_database(registry, args)

    def test_returns_rows(self):
        rows = [_page_obj("r1", "Row 1"), _page_obj("r2", "Row 2")]
        result = self._call(
            {"database_id": "db1"},
            db_result={"results": rows},
        )
        assert result["count"] == 2
        assert result["rows"][0]["title"] == "Row 1"

    def test_missing_database_id_returns_error(self):
        result = self._call({})
        assert "error" in result

    def test_empty_result(self):
        result = self._call({"database_id": "db1"}, db_result={"results": []})
        assert result["rows"] == []
        assert result["count"] == 0

    def test_limit_respected(self):
        rows = [_page_obj(f"r{i}", f"Row {i}") for i in range(10)]
        result = self._call(
            {"database_id": "db1", "limit": 3},
            db_result={"results": rows},
        )
        assert result["count"] == 3

    def test_filter_and_sorts_forwarded(self):
        from brain.agent.toolsets.notion_ext import _notion_query_database

        registry = _make_registry()
        client = _make_client(db_result={"results": []})
        filter_obj = {"property": "Status", "select": {"equals": "Done"}}
        sorts = [{"property": "Due", "direction": "ascending"}]
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            _notion_query_database(
                registry,
                {"database_id": "db1", "filter": filter_obj, "sorts": sorts},
            )
        call_kwargs = client.query_data_source.call_args.kwargs
        assert call_kwargs["filter"] == filter_obj
        assert call_kwargs["sorts"] == sorts

    def test_client_error_returns_error_dict(self):
        from brain.agent.toolsets.notion_ext import _notion_query_database

        registry = _make_registry()
        client = _make_client()
        client.query_data_source.side_effect = RuntimeError("bad db")
        with patch("brain.agent.toolsets.notion_ext._make_client", return_value=client):
            result = _notion_query_database(registry, {"database_id": "db1"})
        assert "error" in result


# ── notion_push_page ───────────────────────────────────────────────────────────


class TestNotionPushPage:
    def _call(self, args, *, write_enabled=True):
        from brain.agent.toolsets.notion_ext import _notion_push_page

        registry = _make_registry(notion_write_enabled=write_enabled)
        projector = MagicMock()
        with (
            patch("brain.connectors.notion.auth.NotionAuth"),
            patch("brain.connectors.notion.client.NotionRESTClient"),
            patch("brain.connectors.notion.projector.NotionProjector", return_value=projector),
            patch("brain.connectors.notion.policy.NotionSyncPolicy"),
        ):
            return _notion_push_page(registry, args)

    def test_push_succeeds(self):
        result = self._call({"page_id": "p1", "content_md": "# Hello"})
        assert result.get("ok") is True
        assert result.get("page_id") == "p1"

    def test_missing_page_id_returns_error(self):
        result = self._call({"content_md": "hello"})
        assert "error" in result

    def test_missing_content_returns_error(self):
        result = self._call({"page_id": "p1", "content_md": ""})
        assert "error" in result

    def test_write_disabled_returns_error(self):
        from brain.agent.toolsets.notion_ext import _notion_push_page

        registry = _make_registry(notion_write_enabled=False)
        result = _notion_push_page(registry, {"page_id": "p1", "content_md": "hello"})
        assert "error" in result
        assert "disabled" in result["error"].lower()


# ── notion_add_comment ─────────────────────────────────────────────────────────


class TestNotionAddComment:
    def _make_comment_client(self):
        cc = MagicMock()
        cc.create_comment.return_value = {"id": "comment-42"}
        return cc

    def _call(self, args, *, write_enabled=True):
        from brain.agent.toolsets.notion_ext import _notion_add_comment

        registry = _make_registry(notion_write_enabled=write_enabled)
        comment_client = self._make_comment_client()
        with (
            patch("brain.connectors.notion.auth.NotionAuth"),
            patch("brain.connectors.notion.client.NotionRESTClient"),
            patch(
                "brain.connectors.notion.comments.NotionCommentClient",
                return_value=comment_client,
            ),
        ):
            return _notion_add_comment(registry, args)

    def test_comment_succeeds(self):
        result = self._call({"page_id": "p1", "text": "Great work!"})
        assert result.get("ok") is True
        assert result.get("comment_id") == "comment-42"

    def test_missing_page_id_returns_error(self):
        result = self._call({"text": "hello"})
        assert "error" in result

    def test_missing_text_returns_error(self):
        result = self._call({"page_id": "p1", "text": ""})
        assert "error" in result

    def test_write_disabled_returns_error(self):
        from brain.agent.toolsets.notion_ext import _notion_add_comment

        registry = _make_registry(notion_write_enabled=False)
        result = _notion_add_comment(registry, {"page_id": "p1", "text": "hi"})
        assert "error" in result
        assert "disabled" in result["error"].lower()

    def test_client_error_returns_error_dict(self):
        from brain.agent.toolsets.notion_ext import _notion_add_comment

        registry = _make_registry(notion_write_enabled=True)
        comment_client = self._make_comment_client()
        comment_client.create_comment.side_effect = RuntimeError("connection refused")
        with (
            patch("brain.connectors.notion.auth.NotionAuth"),
            patch("brain.connectors.notion.client.NotionRESTClient"),
            patch(
                "brain.connectors.notion.comments.NotionCommentClient",
                return_value=comment_client,
            ),
        ):
            result = _notion_add_comment(registry, {"page_id": "p1", "text": "hi"})
        assert "error" in result
