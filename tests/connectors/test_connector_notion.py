"""Tests for Notion connector."""

from brain.connectors.notion import (
    IngestItem,
    NotionConnector,
    _blocks_to_markdown,
    _page_title,
)
from brain.connectors.state import ConnectorStateStore


class TestBlocksToMarkdown:
    def test_paragraph(self):
        blocks = [
            {
                "type": "paragraph",
                "paragraph": {"rich_text": [{"plain_text": "Hello world"}]},
                "has_children": False,
            }
        ]
        md = _blocks_to_markdown(blocks)
        assert "Hello world" in md

    def test_heading(self):
        blocks = [
            {
                "type": "heading_2",
                "heading_2": {"rich_text": [{"plain_text": "Section Title"}]},
                "has_children": False,
            }
        ]
        md = _blocks_to_markdown(blocks)
        assert "## Section Title" in md

    def test_bulleted_list(self):
        blocks = [
            {
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [{"plain_text": "Item one"}]},
                "has_children": False,
            }
        ]
        md = _blocks_to_markdown(blocks)
        assert "- Item one" in md

    def test_code_block(self):
        blocks = [
            {
                "type": "code",
                "code": {
                    "rich_text": [{"plain_text": "print('hi')"}],
                    "language": "python",
                },
                "has_children": False,
            }
        ]
        md = _blocks_to_markdown(blocks)
        assert "```python" in md
        assert "print('hi')" in md

    def test_todo_checked(self):
        blocks = [
            {
                "type": "to_do",
                "to_do": {
                    "rich_text": [{"plain_text": "Done task"}],
                    "checked": True,
                },
                "has_children": False,
            }
        ]
        md = _blocks_to_markdown(blocks)
        assert "[x]" in md


class TestPageTitle:
    def test_extracts_title(self):
        page = {
            "id": "abc123",
            "properties": {
                "Name": {
                    "type": "title",
                    "title": [{"plain_text": "My Page"}],
                }
            },
        }
        assert _page_title(page) == "My Page"

    def test_fallback_to_id(self):
        page = {"id": "abc123", "properties": {}}
        assert _page_title(page) == "abc123"


class TestConnectorStateStore:
    def test_set_and_get_cursor(self, tmp_path):
        db = tmp_path / "state.db"
        store = ConnectorStateStore(db)

        assert store.get_cursor("notion", "last_edited_time") is None

        store.set_cursor("notion", "last_edited_time", "2026-03-29T00:00:00Z")
        assert store.get_cursor("notion", "last_edited_time") == "2026-03-29T00:00:00Z"

        store.set_cursor("notion", "last_edited_time", "2026-03-30T00:00:00Z")
        assert store.get_cursor("notion", "last_edited_time") == "2026-03-30T00:00:00Z"

    def test_list_cursors(self, tmp_path):
        db = tmp_path / "state.db"
        store = ConnectorStateStore(db)

        store.set_cursor("notion", "key1", "val1")
        store.set_cursor("github", "key2", "val2")

        all_cursors = store.list_cursors()
        assert len(all_cursors) == 2

        notion_only = store.list_cursors("notion")
        assert len(notion_only) == 1
        assert notion_only[0]["connector"] == "notion"


class TestNotionConnectorWriteVault:
    def test_write_items_creates_files(self, tmp_path):
        connector = NotionConnector.__new__(NotionConnector)
        items = [
            IngestItem(
                title="Test Page",
                content="# Test Page\n\nSome content.",
                source_id="notion:abc123",
                source_url="https://notion.so/abc123",
            )
        ]

        paths = connector.write_items_to_vault(items, tmp_path)
        assert len(paths) == 1
        assert paths[0].exists()
        content = paths[0].read_text()
        assert "Test Page" in content
        assert "connector: notion" in content
