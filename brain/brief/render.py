"""Markdown renderers for the daily and weekly briefs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def render_today_extras(ctx: dict[str, Any]) -> str:
    """Render the three new daily-brief sections as markdown lines.

    Designed to be appended to the existing deterministic ``sb today``
    output. Returns an empty string when none of the sections has data.
    """
    lines: list[str] = []

    connections = ctx.get("connections") or []
    if connections:
        lines.append("")
        lines.append(f"SURPRISING CONNECTIONS ({len(connections)})")
        for c in connections:
            lines.append(
                f"  {c.get('source_title')} ↔ {c.get('target_title')}  ({c.get('why')})"
            )

    pattern = ctx.get("pattern") or {}
    insights = pattern.get("insights") or []
    if insights:
        lines.append("")
        lines.append(f"CROSS-CAPTURE PATTERN ({len(insights)} cluster(s))")
        for ins in insights[:3]:
            lines.append(f"  {ins[:240]}")
        topics = pattern.get("sample_topics") or []
        if topics:
            lines.append(f"  topics: {', '.join(topics[:6])}")

    oq = ctx.get("open_question") or {}
    if oq.get("question"):
        lines.append("")
        lines.append("OPEN QUESTION")
        lines.append(f"  {oq['question']}")
        if oq.get("source") or oq.get("detail"):
            tail = " · ".join(
                str(x) for x in (oq.get("source"), oq.get("detail")) if x
            )
            lines.append(f"  [from {tail}]")

    return "\n".join(lines)


_VAULT_LOCATION_RE = __import__("re").compile(r"^([^:]+):(\d+)$")


def _evidence_to_link(ev: str) -> str:
    """Turn ``vault/relative/path.md:42`` evidence strings into Obsidian
    wikilinks ``[[vault/relative/path.md#L42|path.md:42]]``. Non-path
    evidence is returned verbatim."""
    m = _VAULT_LOCATION_RE.match(ev.strip())
    if not m:
        return ev
    path, line = m.group(1), m.group(2)
    label = f"{path.rsplit('/', 1)[-1]}:{line}"
    return f"[[{path}#L{line}|{label}]]"


def render_week(ctx: dict[str, Any]) -> str:
    """Render the weekly synthesis as a complete markdown document.

    Includes YAML frontmatter and inline ``[[wikilinks]]`` to source
    evidence so the brief is first-class in Obsidian:
      * Frontmatter renders in the Properties view.
      * Tag ``sb/brief/weekly`` makes it filterable from the tag pane.
      * Knowledge-gap evidence (``path:line``) links into the source note.
    """
    lines: list[str] = []
    today = datetime.now(timezone.utc).date()
    iso_year, iso_week, _ = today.isocalendar()
    window_days = int(ctx.get("window_days") or 7)
    thesis = ctx.get("emerging_thesis") or {}
    contradictions = ctx.get("contradictions") or []
    gaps = ctx.get("knowledge_gaps") or []

    # ── Frontmatter ─────────────────────────────────────────────────────────
    lines.append("---")
    lines.append(f"date: {today.isoformat()}")
    lines.append(f"week: {iso_year}-W{iso_week:02d}")
    lines.append("type: brief")
    lines.append("brief_type: weekly")
    lines.append(f"window_days: {window_days}")
    lines.append(f"created_at: {datetime.now(timezone.utc).isoformat()}")
    lines.append(f"contradiction_count: {len(contradictions)}")
    lines.append(f"knowledge_gap_count: {len(gaps)}")
    lines.append(f"event_count: {int(thesis.get('event_count') or 0)}")
    lines.append("tags: [sb/brief/weekly]")
    lines.append("---")
    lines.append("")

    lines.append(f"# Weekly synthesis — {iso_year}-W{iso_week:02d}")
    lines.append("")

    if thesis.get("thesis"):
        lines.append("## Emerging thesis")
        lines.append("")
        lines.append(thesis["thesis"])
        themes = thesis.get("top_themes") or []
        if themes:
            lines.append("")
            lines.append(f"_Recurring themes: {', '.join(themes[:8])}_")
        lines.append("")
    else:
        lines.append("## Emerging thesis")
        lines.append("")
        lines.append("_(no thesis surfaced — corpus too small)_")
        lines.append("")

    lines.append("## Contradictions")
    lines.append("")
    if contradictions:
        for c in contradictions:
            sev = c.get("severity") or 0.0
            ma, mb = c.get("memory_a") or "", c.get("memory_b") or ""
            mem_links = ""
            if ma or mb:
                ids = [m for m in (ma, mb) if m]
                mem_links = "  _(memories: " + ", ".join(ids) + ")_"
            lines.append(
                f"- **{c.get('description', '')}**  _(severity {sev:.2f})_{mem_links}"
            )
    else:
        lines.append("_No unresolved tensions tracked._")
    lines.append("")

    lines.append("## Knowledge gaps")
    lines.append("")
    if gaps:
        for g in gaps:
            evidence = ", ".join(_evidence_to_link(e) for e in (g.get("evidence") or []))
            lines.append(f"- **{g.get('topic', '')}** — {g.get('why', '')}  _{evidence}_")
    else:
        lines.append("_No gaps surfaced._")
    lines.append("")

    return "\n".join(lines).rstrip() + "\n"
