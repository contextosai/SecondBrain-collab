"""Shared helper functions for CLI commands."""

from datetime import datetime
from pathlib import Path

from brain.providers import make_provider, make_provider_chain


def _context_pack_to_markdown(context_pack) -> str:
    lines = [
        f"# Context Pack {getattr(context_pack, 'pack_id', '')}",
        "",
        f"Schema Version: {getattr(context_pack, 'schema_version', 'context_pack.v2')}",
        "",
        f"Intent: {context_pack.intent}",
        "",
        "## Relevant Facts",
    ]
    for fact in context_pack.relevant_facts:
        anchor = getattr(fact, "anchor", None) or getattr(fact, "source_anchor", "")
        text = getattr(fact, "text", None) or getattr(fact, "content", "")
        lines.append(f"- {anchor}")
        lines.append(f"  - {text[:220].replace(chr(10), ' ')}")
    lines.append("")
    lines.append("## Open Loops")
    for loop in getattr(context_pack, "open_loops", []):
        lines.append(f"- {loop}")
    lines.append("")
    lines.append("## Prior Decisions")
    for d in getattr(context_pack, "prior_decisions", []):
        title = d.title if hasattr(d, "title") else str(d)
        lines.append(f"- {title}")
    lines.append("")
    lines.append("## Suggested Plan")
    for s in getattr(context_pack, "suggested_plan", []):
        title = s.title if hasattr(s, "title") else str(s)
        lines.append(f"- {title}")
    return "\n".join(lines)


def _get_provider(settings):
    """Get an LLM provider from settings."""
    provider_names = settings.resilience.providers
    if len(provider_names) > 1:
        return make_provider_chain(
            provider_names, cooldown_seconds=settings.resilience.cooldown_seconds
        )
    return make_provider(provider_names[0] if provider_names else "openai", model=None)


def _load_previous_brief(briefs_dir: str, current_date=None):
    """Load the most recent previous brief for delta comparison."""
    from brain.research.models import DailyBrief, BriefItem

    briefs_path = Path(briefs_dir)
    if not briefs_path.exists():
        return None
    files = sorted(briefs_path.glob("*-what-matters.md"), reverse=True)
    if not files:
        return None
    # Skip the file for the current date if it exists
    current_date_str = (current_date or datetime.now().date()).isoformat()
    for f in files:
        if current_date_str not in f.name:
            # Parse headlines from the markdown
            text = f.read_text(encoding="utf-8")
            items = []
            for line in text.splitlines():
                if line.startswith("## ") and line[3:4].isdigit():
                    headline = line.split(". ", 1)[-1] if ". " in line else line[3:]
                    items.append(BriefItem(headline=headline, summary="", so_what=""))
            if items:
                date_str = f.stem.replace("-what-matters", "")
                return DailyBrief(date=date_str, items=items)
    return None
