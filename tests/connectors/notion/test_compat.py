"""Backward-compatibility tests for brain.connectors.notion package.

Verifies that all legacy imports and call patterns still work after
the refactor from notion.py to the notion/ package.
"""

from __future__ import annotations


from brain.connectors.notion import (
    IngestItem,
    NotionConnector,
    _blocks_to_markdown,
    _page_title,
)


class TestLegacyImports:
    def test_ingest_item_importable(self):
        assert IngestItem is not None

    def test_notion_connector_importable(self):
        assert NotionConnector is not None

    def test_blocks_to_markdown_importable(self):
        assert callable(_blocks_to_markdown)

    def test_page_title_importable(self):
        assert callable(_page_title)


class TestLegacyBlocksToMarkdown:
    """Exact replicas of the original TestBlocksToMarkdown tests."""

    def test_paragraph(self):
        blocks = [
            {
                "type": "paragraph",
                "paragraph": {"rich_text": [{"plain_text": "Hello world"}]},
                "has_children": False,
            }
        ]
        assert "Hello world" in _blocks_to_markdown(blocks)

    def test_heading(self):
        blocks = [
            {
                "type": "heading_2",
                "heading_2": {"rich_text": [{"plain_text": "Section Title"}]},
                "has_children": False,
            }
        ]
        assert "## Section Title" in _blocks_to_markdown(blocks)

    def test_bulleted_list(self):
        blocks = [
            {
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [{"plain_text": "Item one"}]},
                "has_children": False,
            }
        ]
        assert "- Item one" in _blocks_to_markdown(blocks)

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
        assert "[x]" in _blocks_to_markdown(blocks)


class TestLegacyPageTitle:
    """Exact replicas of the original TestPageTitle tests."""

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
        """Original behavior: falls back to page["id"], not empty string."""
        page = {"id": "abc123", "properties": {}}
        assert _page_title(page) == "abc123"


class TestLegacyNotionConnectorWriteVault:
    """Exact replica of the original TestNotionConnectorWriteVault test."""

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


class TestLegacyIngestItem:
    def test_dataclass_construction(self):
        item = IngestItem(
            title="T",
            content="C",
            source_id="notion:x",
            source_url="https://notion.so/x",
        )
        assert item.title == "T"
        assert item.content == "C"
        assert item.source_id == "notion:x"
        assert item.metadata == {}

    def test_metadata_field(self):
        item = IngestItem(
            title="T",
            content="C",
            source_id="s",
            source_url="u",
            metadata={"key": "val"},
        )
        assert item.metadata["key"] == "val"
