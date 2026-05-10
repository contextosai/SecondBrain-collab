"""Tests for brain.connectors.notion.mapper."""

from __future__ import annotations


from brain.connectors.notion.mapper import (
    extract_page_title,
    extract_database_title,
    extract_property_value,
    page_to_ingest_item,
    _rich_text_to_str,
)


def _rt(text: str) -> list[dict]:
    return [{"plain_text": text, "type": "text"}]


def _make_page(title: str = "My Page", page_id: str = "abc-123") -> dict:
    return {
        "object": "page",
        "id": page_id,
        "url": f"https://notion.so/{page_id}",
        "last_edited_time": "2026-03-01T00:00:00Z",
        "created_time": "2026-01-01T00:00:00Z",
        "properties": {"Name": {"type": "title", "title": _rt(title)}},
    }


class TestExtractPageTitle:
    def test_name_property(self):
        assert extract_page_title(_make_page("Hello")) == "Hello"

    def test_title_key(self):
        page = {
            "id": "x",
            "properties": {"title": {"type": "title", "title": _rt("From title key")}},
        }
        assert extract_page_title(page) == "From title key"

    def test_Title_key(self):
        page = {
            "id": "x",
            "properties": {"Title": {"type": "title", "title": _rt("Capital T")}},
        }
        assert extract_page_title(page) == "Capital T"

    def test_Page_key(self):
        page = {
            "id": "x",
            "properties": {"Page": {"type": "title", "title": _rt("Page key")}},
        }
        assert extract_page_title(page) == "Page key"

    def test_fallback_scan(self):
        page = {
            "id": "x",
            "properties": {"CustomProp": {"type": "title", "title": _rt("Scanned")}},
        }
        assert extract_page_title(page) == "Scanned"

    def test_empty_properties_returns_id(self):
        page = {"id": "pg-id", "properties": {}}
        # Unlike _page_title(), extract_page_title() returns "" (not ID)
        assert extract_page_title(page) == ""

    def test_missing_properties_returns_empty(self):
        page = {"id": "pg-id"}
        assert extract_page_title(page) == ""

    def test_multi_rich_text(self):
        page = {
            "id": "x",
            "properties": {
                "Name": {
                    "type": "title",
                    "title": [{"plain_text": "Hello "}, {"plain_text": "World"}],
                }
            },
        }
        assert extract_page_title(page) == "Hello World"


class TestExtractDatabaseTitle:
    def test_extracts_title(self):
        db = {"id": "db-1", "title": _rt("My Database")}
        assert extract_database_title(db) == "My Database"

    def test_empty_title(self):
        db = {"id": "db-1", "title": []}
        assert extract_database_title(db) == ""

    def test_missing_title(self):
        db = {"id": "db-1"}
        assert extract_database_title(db) == ""


class TestExtractPropertyValue:
    def test_title(self):
        prop = {"type": "title", "title": _rt("Title val")}
        assert extract_property_value(prop) == "Title val"

    def test_rich_text(self):
        prop = {"type": "rich_text", "rich_text": _rt("Rich text")}
        assert extract_property_value(prop) == "Rich text"

    def test_select(self):
        prop = {"type": "select", "select": {"name": "Done"}}
        assert extract_property_value(prop) == "Done"

    def test_select_none(self):
        prop = {"type": "select", "select": None}
        assert extract_property_value(prop) == ""

    def test_multi_select(self):
        prop = {
            "type": "multi_select",
            "multi_select": [{"name": "A"}, {"name": "B"}],
        }
        assert extract_property_value(prop) == "A, B"

    def test_status(self):
        prop = {"type": "status", "status": {"name": "In Progress"}}
        assert extract_property_value(prop) == "In Progress"

    def test_date(self):
        prop = {"type": "date", "date": {"start": "2026-03-01"}}
        assert extract_property_value(prop) == "2026-03-01"

    def test_checkbox_true(self):
        prop = {"type": "checkbox", "checkbox": True}
        assert extract_property_value(prop) == "true"

    def test_checkbox_false(self):
        prop = {"type": "checkbox", "checkbox": False}
        assert extract_property_value(prop) == "false"

    def test_number(self):
        prop = {"type": "number", "number": 42}
        assert extract_property_value(prop) == "42"

    def test_url(self):
        prop = {"type": "url", "url": "https://example.com"}
        assert extract_property_value(prop) == "https://example.com"

    def test_email(self):
        prop = {"type": "email", "email": "test@example.com"}
        assert extract_property_value(prop) == "test@example.com"

    def test_people(self):
        prop = {
            "type": "people",
            "people": [{"name": "Alice"}, {"name": "Bob"}],
        }
        assert extract_property_value(prop) == "Alice, Bob"

    def test_unknown_type(self):
        prop = {"type": "some_new_type", "some_new_type": {"data": "x"}}
        assert extract_property_value(prop) == ""


class TestPageToIngestItem:
    def test_basic_conversion(self):
        page = _make_page("Sprint Notes")
        item = page_to_ingest_item(page, "## Notes\n\nKey decisions made.")
        assert item.title == "Sprint Notes"
        assert "Sprint Notes" in item.content
        assert "Key decisions made" in item.content
        assert item.source_id == "notion:abc-123"
        assert item.source_url == "https://notion.so/abc-123"

    def test_empty_content_gets_placeholder(self):
        page = _make_page("Empty Page")
        item = page_to_ingest_item(page, "")
        assert "(empty page)" in item.content

    def test_metadata_fields(self):
        page = _make_page()
        item = page_to_ingest_item(page, "content")
        assert item.metadata["connector"] == "notion"
        assert item.metadata["notion_page_id"] == "abc-123"
        assert item.metadata["last_edited_time"] == "2026-03-01T00:00:00Z"

    def test_url_fallback(self):
        page = {"id": "abc123", "object": "page", "properties": {}}
        item = page_to_ingest_item(page, "x")
        assert "abc123" in item.source_url


class TestRichTextToStr:
    def test_basic(self):
        assert _rich_text_to_str([{"plain_text": "Hello"}]) == "Hello"

    def test_concatenates(self):
        rt = [{"plain_text": "A"}, {"plain_text": "B"}]
        assert _rich_text_to_str(rt) == "AB"

    def test_skips_non_dicts(self):
        assert _rich_text_to_str(["not a dict"]) == ""

    def test_empty(self):
        assert _rich_text_to_str([]) == ""
