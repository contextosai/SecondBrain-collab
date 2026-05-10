"""Notion API object → SecondBrain typed entity transformations.

All functions are pure (no I/O). Errors are surfaced via return values,
not exceptions, so callers can batch-process pages without crashing.
"""

from __future__ import annotations

from typing import Any

from brain.connectors.notion.models import IngestItem


CONNECTOR_NAME = "notion"


def extract_page_title(page: dict[str, Any]) -> str:
    """Extract the title string from a Notion page object.

    Checks common title property keys first ("Name", "title", "Title",
    "Page"), then falls back to scanning all properties for type=title,
    then returns the page ID as a last resort.

    This is the canonical title extractor for new code.  The legacy
    ``_page_title()`` function in ``__init__.py`` preserves the original
    fallback-to-ID behavior for backward compatibility.
    """
    props = page.get("properties") or {}
    for key in ("Name", "title", "Title", "Page"):
        prop = props.get(key)
        if not prop:
            continue
        if isinstance(prop, dict) and prop.get("type") == "title":
            text = _rich_text_to_str(prop.get("title") or [])
            if text:
                return text
    # Fallback: scan all properties for type=title
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            text = _rich_text_to_str(prop.get("title") or [])
            if text:
                return text
    return ""


def page_to_ingest_item(page: dict[str, Any], markdown_content: str) -> IngestItem:
    """Convert a Notion page + pre-rendered markdown into an IngestItem."""
    page_id = str(page.get("id", ""))
    title = extract_page_title(page) or page_id
    url = str(page.get("url") or f"https://notion.so/{page_id.replace('-', '')}")
    last_edited = str(page.get("last_edited_time", ""))

    content = markdown_content.strip()
    if not content:
        content = f"# {title}\n\n(empty page)"
    else:
        content = f"# {title}\n\n{content}"

    return IngestItem(
        title=title,
        content=content,
        source_id=f"notion:{page_id}",
        source_url=url,
        metadata={
            "connector": CONNECTOR_NAME,
            "notion_page_id": page_id,
            "last_edited_time": last_edited,
        },
    )


def extract_database_title(db: dict[str, Any]) -> str:
    """Extract title from a Notion database object."""
    title_parts = db.get("title") or []
    return _rich_text_to_str(title_parts)


def extract_property_value(prop: dict[str, Any]) -> str:
    """Extract a human-readable string value from any Notion property object."""
    ptype = prop.get("type", "")
    data = prop.get(ptype)
    if data is None:
        return ""
    if ptype == "title":
        return _rich_text_to_str(data if isinstance(data, list) else [])
    if ptype == "rich_text":
        return _rich_text_to_str(data if isinstance(data, list) else [])
    if ptype == "select":
        return str((data or {}).get("name", ""))
    if ptype == "multi_select":
        return ", ".join(item.get("name", "") for item in (data or []))
    if ptype == "status":
        return str((data or {}).get("name", ""))
    if ptype == "date":
        return str((data or {}).get("start", ""))
    if ptype == "checkbox":
        return "true" if data else "false"
    if ptype == "number":
        return str(data) if data is not None else ""
    if ptype == "url":
        return str(data or "")
    if ptype == "email":
        return str(data or "")
    if ptype == "phone_number":
        return str(data or "")
    if ptype == "people":
        names = []
        for person in data or []:
            name = person.get("name") or person.get("id") or ""
            names.append(name)
        return ", ".join(names)
    if ptype == "relation":
        ids = [r.get("id", "") for r in (data or [])]
        return ", ".join(ids)
    if ptype == "formula":
        formula_type = (data or {}).get("type", "")
        formula_data = (data or {}).get(formula_type)
        if isinstance(formula_data, (str, int, float, bool)):
            return str(formula_data)
        return ""
    return ""


# ── Internal helpers ──────────────────────────────────────────────────────────


def _rich_text_to_str(rich_text: list[dict[str, Any]]) -> str:
    return "".join(part.get("plain_text", "") for part in rich_text if isinstance(part, dict))
