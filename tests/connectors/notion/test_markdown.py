"""Tests for brain.connectors.notion.markdown — bidirectional conversion."""

from __future__ import annotations


from brain.connectors.notion.markdown import (
    blocks_to_markdown,
    markdown_to_blocks,
    _rich_text,
)


# ── blocks_to_markdown ────────────────────────────────────────────────────────


class TestBlocksToMarkdown:
    def test_paragraph(self):
        blocks = [{"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Hello"}]}}]
        assert "Hello" in blocks_to_markdown(blocks)

    def test_heading_1(self):
        blocks = [{"type": "heading_1", "heading_1": {"rich_text": [{"plain_text": "Top"}]}}]
        assert "# Top" in blocks_to_markdown(blocks)

    def test_heading_2(self):
        blocks = [{"type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "Sub"}]}}]
        assert "## Sub" in blocks_to_markdown(blocks)

    def test_heading_3(self):
        blocks = [{"type": "heading_3", "heading_3": {"rich_text": [{"plain_text": "Small"}]}}]
        assert "### Small" in blocks_to_markdown(blocks)

    def test_bulleted_list(self):
        blocks = [
            {
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [{"plain_text": "Item"}]},
            }
        ]
        assert "- Item" in blocks_to_markdown(blocks)

    def test_numbered_list(self):
        blocks = [
            {
                "type": "numbered_list_item",
                "numbered_list_item": {"rich_text": [{"plain_text": "First"}]},
            }
        ]
        assert "1. First" in blocks_to_markdown(blocks)

    def test_todo_checked(self):
        blocks = [
            {
                "type": "to_do",
                "to_do": {"rich_text": [{"plain_text": "Done"}], "checked": True},
            }
        ]
        assert "[x]" in blocks_to_markdown(blocks)

    def test_todo_unchecked(self):
        blocks = [
            {
                "type": "to_do",
                "to_do": {"rich_text": [{"plain_text": "Pending"}], "checked": False},
            }
        ]
        assert "[ ]" in blocks_to_markdown(blocks)

    def test_code_block(self):
        blocks = [
            {
                "type": "code",
                "code": {"rich_text": [{"plain_text": "x = 1"}], "language": "python"},
            }
        ]
        result = blocks_to_markdown(blocks)
        assert "```python" in result
        assert "x = 1" in result

    def test_quote(self):
        blocks = [{"type": "quote", "quote": {"rich_text": [{"plain_text": "Wisdom"}]}}]
        assert "> Wisdom" in blocks_to_markdown(blocks)

    def test_divider(self):
        blocks = [{"type": "divider", "divider": {}}]
        assert "---" in blocks_to_markdown(blocks)

    def test_toggle(self):
        blocks = [{"type": "toggle", "toggle": {"rich_text": [{"plain_text": "Click"}]}}]
        result = blocks_to_markdown(blocks)
        assert "Click" in result
        assert "<details>" in result

    def test_callout(self):
        blocks = [
            {
                "type": "callout",
                "callout": {
                    "rich_text": [{"plain_text": "Note"}],
                    "icon": {"emoji": "💡"},
                },
            }
        ]
        result = blocks_to_markdown(blocks)
        assert "💡" in result
        assert "Note" in result

    def test_nested_children(self):
        child = {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Child"}]}}
        parent = {
            "type": "toggle",
            "toggle": {"rich_text": [{"plain_text": "Parent"}]},
            "has_children": True,
            "children": [child],
        }
        result = blocks_to_markdown([parent])
        assert "Parent" in result
        assert "Child" in result

    def test_empty_blocks(self):
        assert blocks_to_markdown([]) == ""

    def test_double_newline_separator(self):
        blocks = [
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "A"}]}},
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "B"}]}},
        ]
        result = blocks_to_markdown(blocks)
        assert "\n\nA\n\nB" in result or "A\n\nB" in result

    def test_fallback_unknown_block_with_text(self):
        blocks = [
            {"type": "unknown_type", "unknown_type": {"rich_text": [{"plain_text": "Mystery"}]}}
        ]
        assert "Mystery" in blocks_to_markdown(blocks)


# ── markdown_to_blocks ────────────────────────────────────────────────────────


class TestMarkdownToBlocks:
    def test_paragraph(self):
        blocks = markdown_to_blocks("Just a paragraph")
        assert len(blocks) == 1
        assert blocks[0]["type"] == "paragraph"
        assert "Just a paragraph" in blocks[0]["paragraph"]["rich_text"][0]["text"]["content"]

    def test_heading_1(self):
        blocks = markdown_to_blocks("# Title")
        assert blocks[0]["type"] == "heading_1"
        assert "Title" in blocks[0]["heading_1"]["rich_text"][0]["text"]["content"]

    def test_heading_2(self):
        blocks = markdown_to_blocks("## Sub")
        assert blocks[0]["type"] == "heading_2"

    def test_heading_3(self):
        blocks = markdown_to_blocks("### Small")
        assert blocks[0]["type"] == "heading_3"

    def test_bulleted_list(self):
        blocks = markdown_to_blocks("- Bullet item")
        assert blocks[0]["type"] == "bulleted_list_item"
        assert "Bullet item" in blocks[0]["bulleted_list_item"]["rich_text"][0]["text"]["content"]

    def test_numbered_list(self):
        blocks = markdown_to_blocks("1. First item")
        assert blocks[0]["type"] == "numbered_list_item"

    def test_todo_unchecked(self):
        blocks = markdown_to_blocks("- [ ] Task")
        assert blocks[0]["type"] == "to_do"
        assert not blocks[0]["to_do"]["checked"]
        assert "Task" in blocks[0]["to_do"]["rich_text"][0]["text"]["content"]

    def test_todo_checked(self):
        blocks = markdown_to_blocks("- [x] Done")
        assert blocks[0]["type"] == "to_do"
        assert blocks[0]["to_do"]["checked"]

    def test_todo_checked_uppercase(self):
        blocks = markdown_to_blocks("- [X] Also done")
        assert blocks[0]["to_do"]["checked"]

    def test_code_fence(self):
        md = "```python\nx = 1\n```"
        blocks = markdown_to_blocks(md)
        assert blocks[0]["type"] == "code"
        assert blocks[0]["code"]["language"] == "python"
        assert "x = 1" in blocks[0]["code"]["rich_text"][0]["text"]["content"]

    def test_code_fence_no_lang(self):
        md = "```\nsome code\n```"
        blocks = markdown_to_blocks(md)
        assert blocks[0]["type"] == "code"

    def test_blockquote(self):
        blocks = markdown_to_blocks("> A wise saying")
        assert blocks[0]["type"] == "quote"
        assert "A wise saying" in blocks[0]["quote"]["rich_text"][0]["text"]["content"]

    def test_divider(self):
        blocks = markdown_to_blocks("---")
        assert blocks[0]["type"] == "divider"

    def test_empty_lines_skipped(self):
        blocks = markdown_to_blocks("\n\n\nHello\n\n")
        assert len(blocks) == 1
        assert blocks[0]["type"] == "paragraph"

    def test_empty_string(self):
        assert markdown_to_blocks("") == []

    def test_mixed_content(self):
        md = "# Heading\n\nParagraph text\n\n- Bullet A\n- Bullet B\n\n1. Numbered"
        blocks = markdown_to_blocks(md)
        types = [b["type"] for b in blocks]
        assert "heading_1" in types
        assert "paragraph" in types
        assert "bulleted_list_item" in types
        assert "numbered_list_item" in types

    def test_max_blocks_cap(self):
        # Generate more than 100 lines
        many_lines = "\n".join(f"Line {i}" for i in range(150))
        blocks = markdown_to_blocks(many_lines)
        assert len(blocks) <= 100

    def test_text_truncated_at_limit(self):
        long_text = "x" * 3000
        blocks = markdown_to_blocks(long_text)
        content = blocks[0]["paragraph"]["rich_text"][0]["text"]["content"]
        assert len(content) <= 2000


# ── _rich_text helper ─────────────────────────────────────────────────────────


class TestRichTextHelper:
    def test_basic(self):
        rt = _rich_text("Hello")
        assert len(rt) == 1
        assert rt[0]["type"] == "text"
        assert rt[0]["text"]["content"] == "Hello"
        assert rt[0]["plain_text"] == "Hello"

    def test_truncates(self):
        long = "x" * 3000
        rt = _rich_text(long)
        assert len(rt[0]["text"]["content"]) == 2000


# ── Round-trip smoke test ─────────────────────────────────────────────────────


class TestRoundTrip:
    def test_blocks_to_markdown_to_blocks_preserves_structure(self):
        """Rough round-trip: blocks→md→blocks preserves block types."""
        original_blocks = [
            {"type": "heading_1", "heading_1": {"rich_text": [{"plain_text": "Title"}]}},
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Body"}]}},
            {
                "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": [{"plain_text": "Item"}]},
            },
        ]
        md = blocks_to_markdown(original_blocks)
        re_blocks = markdown_to_blocks(md)
        types = [b["type"] for b in re_blocks]
        assert "heading_1" in types
        assert "paragraph" in types
        assert "bulleted_list_item" in types
