"""Browser clip payload adapter for the capture pipeline."""

from __future__ import annotations

from typing import Any

from brain.ingest.models import RawCapture, SourceType, UserIntent


def capture_from_browser_clip(payload: dict[str, Any]) -> RawCapture:
    """Normalize a browser clip payload into a RawCapture."""
    url = str(payload.get("url") or "").strip()
    title = str(payload.get("title") or payload.get("page_title") or "Browser clip").strip()
    browser = str(payload.get("browser") or "").strip()
    selection = str(payload.get("selection") or "").strip()
    markdown = str(payload.get("markdown") or "").strip()
    text = str(payload.get("text") or "").strip()
    note = str(payload.get("note") or "").strip()
    clipped_at = str(payload.get("clipped_at") or "").strip()
    tags = [str(tag).strip() for tag in payload.get("tags") or [] if str(tag).strip()]
    project = str(payload.get("project") or "").strip() or None
    mode = "selection" if selection else "page"
    body = selection or markdown or text
    lines = [
        f"# Browser Clip: {title or 'Untitled'}",
        "",
        f"URL: {url or '-'}",
        f"Browser: {browser or '-'}",
        f"Mode: {mode}",
        f"Clipped At: {clipped_at or '-'}",
    ]
    if note:
        lines.extend(["", "## Note", "", note])
    lines.extend(["", "## Content", "", body or "(no clip content provided)"])
    capture = RawCapture(
        source_type=SourceType.BROWSER_CLIP,
        source_ref=url or None,
        title_hint=title or "Browser clip",
        raw_text="\n".join(lines).strip(),
        tags=tags,
        project_hint=project,
        user_intent=UserIntent.REFERENCE,
        metadata={
            "browser_clip": {
                "url": url or None,
                "browser": browser or None,
                "mode": mode,
                "clipped_at": clipped_at or None,
            }
        },
    )
    capture.compute_checksum()
    return capture
