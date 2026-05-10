"""Bidirectional Notion blocks ↔ Markdown conversion.

blocks_to_markdown():  Notion block list → Markdown string
markdown_to_blocks():  Markdown string → Notion block list (for writeback)

The blocks_to_markdown() function is a direct port of the original
_blocks_to_markdown() from brain/connectors/notion.py and must
produce identical output to preserve backward compatibility.
"""

from __future__ import annotations

import re
from typing import Any


# ── Notion blocks → Markdown ──────────────────────────────────────────────────


def blocks_to_markdown(blocks: list[dict[str, Any]], depth: int = 0) -> str:
    """Convert Notion block objects to Markdown text.

    Preserves the original double-newline join behavior.
    """
    lines: list[str] = []
    indent = "  " * depth

    for block in blocks:
        btype = block.get("type", "")
        data = block.get(btype, {})
        rich_text = data.get("rich_text", [])
        text = "".join(rt.get("plain_text", "") for rt in rich_text)

        if btype == "paragraph":
            lines.append(f"{indent}{text}")
        elif btype.startswith("heading_"):
            level = int(btype[-1]) if btype[-1].isdigit() else 1
            lines.append(f"{'#' * level} {text}")
        elif btype == "bulleted_list_item":
            lines.append(f"{indent}- {text}")
        elif btype == "numbered_list_item":
            lines.append(f"{indent}1. {text}")
        elif btype == "to_do":
            checked = "x" if data.get("checked") else " "
            lines.append(f"{indent}- [{checked}] {text}")
        elif btype == "code":
            lang = data.get("language", "")
            lines.append(f"{indent}```{lang}")
            lines.append(f"{indent}{text}")
            lines.append(f"{indent}```")
        elif btype == "quote":
            lines.append(f"{indent}> {text}")
        elif btype == "divider":
            lines.append("---")
        elif btype == "toggle":
            lines.append(f"{indent}<details><summary>{text}</summary></details>")
        elif btype == "callout":
            icon = data.get("icon", {}).get("emoji", "")
            lines.append(f"{indent}> {icon} {text}")
        elif text:
            lines.append(f"{indent}{text}")

        if block.get("has_children") and block.get("children"):
            lines.append(blocks_to_markdown(block["children"], depth + 1))

    return "\n\n".join(line for line in lines if line)


# ── Markdown → Notion blocks ──────────────────────────────────────────────────

# Maximum blocks Notion accepts per append-block-children call
_MAX_BLOCKS_PER_CALL = 100

# Maximum characters per rich_text element (Notion limit)
_MAX_RICH_TEXT_CHARS = 2000


def markdown_to_blocks(markdown: str) -> list[dict[str, Any]]:
    """Convert a Markdown string to Notion block objects.

    Supports:
    - Headings (#, ##, ###)
    - Paragraphs
    - Bulleted lists (-)
    - Numbered lists (1.)
    - To-do items (- [ ] / - [x])
    - Code fences (``` lang ... ```)
    - Blockquotes (>)
    - Dividers (--- on its own line)
    - Callouts (> emoji text — first non-space char is emoji)

    Returns at most _MAX_BLOCKS_PER_CALL blocks; callers should batch
    larger content across multiple append-block-children calls.
    """
    blocks: list[dict[str, Any]] = []
    lines = markdown.splitlines()
    i = 0

    while i < len(lines) and len(blocks) < _MAX_BLOCKS_PER_CALL:
        line = lines[i]

        # ── Code fence ───────────────────────────────────────────────────────
        if line.lstrip().startswith("```"):
            lang = line.lstrip()[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].lstrip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1  # skip closing ```
            code_text = "\n".join(code_lines)
            blocks.append(_code_block(code_text, lang))
            continue

        # ── Divider ───────────────────────────────────────────────────────────
        if re.match(r"^\s*---+\s*$", line):
            blocks.append({"object": "block", "type": "divider", "divider": {}})
            i += 1
            continue

        # ── Headings ─────────────────────────────────────────────────────────
        heading_match = re.match(r"^(#{1,3})\s+(.*)", line)
        if heading_match:
            level = len(heading_match.group(1))
            text = heading_match.group(2).strip()
            htype = f"heading_{level}"
            blocks.append(
                {
                    "object": "block",
                    "type": htype,
                    htype: {"rich_text": _rich_text(text)},
                }
            )
            i += 1
            continue

        # ── To-do ─────────────────────────────────────────────────────────────
        todo_match = re.match(r"^\s*-\s+\[([ xX])\]\s+(.*)", line)
        if todo_match:
            checked = todo_match.group(1).lower() == "x"
            text = todo_match.group(2).strip()
            blocks.append(
                {
                    "object": "block",
                    "type": "to_do",
                    "to_do": {"rich_text": _rich_text(text), "checked": checked},
                }
            )
            i += 1
            continue

        # ── Bulleted list ─────────────────────────────────────────────────────
        bullet_match = re.match(r"^\s*[-*+]\s+(.*)", line)
        if bullet_match:
            text = bullet_match.group(1).strip()
            blocks.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {"rich_text": _rich_text(text)},
                }
            )
            i += 1
            continue

        # ── Numbered list ─────────────────────────────────────────────────────
        num_match = re.match(r"^\s*\d+\.\s+(.*)", line)
        if num_match:
            text = num_match.group(1).strip()
            blocks.append(
                {
                    "object": "block",
                    "type": "numbered_list_item",
                    "numbered_list_item": {"rich_text": _rich_text(text)},
                }
            )
            i += 1
            continue

        # ── Blockquote / callout ──────────────────────────────────────────────
        if line.startswith(">"):
            text = line[1:].strip()
            # Treat as callout if text starts with an emoji-like character
            first_char = text[:1]
            if first_char and _is_emoji_start(first_char):
                emoji = first_char
                rest = text[1:].strip()
                blocks.append(
                    {
                        "object": "block",
                        "type": "callout",
                        "callout": {
                            "rich_text": _rich_text(rest),
                            "icon": {"type": "emoji", "emoji": emoji},
                        },
                    }
                )
            else:
                blocks.append(
                    {
                        "object": "block",
                        "type": "quote",
                        "quote": {"rich_text": _rich_text(text)},
                    }
                )
            i += 1
            continue

        # ── Empty line — skip ─────────────────────────────────────────────────
        if not line.strip():
            i += 1
            continue

        # ── Paragraph (default) ───────────────────────────────────────────────
        blocks.append(
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": _rich_text(line.strip())},
            }
        )
        i += 1

    return blocks


# ── Helpers ───────────────────────────────────────────────────────────────────


def _rich_text(text: str) -> list[dict[str, Any]]:
    """Build a minimal Notion rich_text array, truncating to API limit."""
    truncated = text[:_MAX_RICH_TEXT_CHARS]
    return [{"type": "text", "text": {"content": truncated}, "plain_text": truncated}]


def _code_block(code: str, language: str = "") -> dict[str, Any]:
    return {
        "object": "block",
        "type": "code",
        "code": {
            "rich_text": _rich_text(code[:_MAX_RICH_TEXT_CHARS]),
            "language": language or "plain text",
        },
    }


def _is_emoji_start(char: str) -> bool:
    """Rough heuristic: emoji code points are >= U+1F300."""
    try:
        return ord(char) >= 0x1F300
    except TypeError:
        return False
