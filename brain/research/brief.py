"""Daily 'What Matters' brief builder."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.eval import generate_with_prompt
from brain.prompts import PromptStore

from .models import (
    BriefCluster,
    BriefItem,
    CompetitiveDelta,
    DailyBrief,
    SourceItem,
)
from .sources import SourceFetcher, deduplicate_items, normalize_items

if TYPE_CHECKING:
    from brain.providers.base import LLMProvider
    from brain.state import EventLog

_PROMPT_STORE = PromptStore(allow_overrides=False)


class BriefBuilder:
    """Orchestrates the daily brief workflow."""

    def __init__(
        self,
        provider: LLMProvider,
        event_log: EventLog,
        *,
        enable_web: bool = True,
    ) -> None:
        self.provider = provider
        self.event_log = event_log
        self.fetcher = SourceFetcher(enable_web=enable_web)

    def build(
        self,
        sources: list[str],
        charters: list[str],
        *,
        brief_date: date | None = None,
        max_items: int = 25,
        previous_brief: DailyBrief | None = None,
    ) -> DailyBrief:
        """Run the full brief pipeline and return a DailyBrief."""
        brief_date = brief_date or date.today()

        # 1. Fetch
        raw_items = self.fetcher.fetch_all(sources, max_items=max_items)
        items = deduplicate_items(normalize_items(raw_items))
        if not items:
            return DailyBrief(
                date=brief_date.isoformat(),
                source_count=0,
                charters=charters,
            )

        # 2. Cluster via LLM
        clusters = self._cluster_items(items, charters)

        # 3. Generate bullets
        bullets = self._generate_bullets(clusters, items, charters)

        # 4. Competitive delta
        delta = None
        if previous_brief and previous_brief.items:
            delta = self._compute_delta(previous_brief, bullets)

        brief = DailyBrief(
            date=brief_date.isoformat(),
            items=bullets,
            delta=delta,
            source_count=len(items),
            charters=charters,
        )
        return brief

    def save_brief(self, brief: DailyBrief, output_dir: str | Path) -> Path:
        """Render brief to markdown and save to output_dir."""
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        filename = f"{brief.date}-what-matters.md"
        path = out / filename
        path.write_text(render_brief_markdown(brief), encoding="utf-8")

        # Log event
        self.event_log.log_action(
            action_type="research_brief",
            description=f"Generated daily brief for {brief.date}",
            input_data={
                "date": brief.date,
                "source_count": brief.source_count,
                "charters": brief.charters,
            },
            output_data={
                "path": str(path),
                "bullet_count": len(brief.items),
            },
        )
        return path

    # -- LLM helpers ---------------------------------------------------------

    def _cluster_items(self, items: list[SourceItem], charters: list[str]) -> list[BriefCluster]:
        """Ask the LLM to cluster source items into 5 groups."""
        items_json = json.dumps(
            [
                {"index": i, "title": it.title, "content": it.content[:800]}
                for i, it in enumerate(items)
            ],
            indent=2,
        )
        runtime = generate_with_prompt(
            self.provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="research.brief.cluster",
            variables={
                "charters": ", ".join(charters),
                "items_json": items_json,
            },
            tools=[],
            request_text="Cluster research items into brief themes",
            context_text=items_json,
            callsite="research.brief.cluster",
            event_log=self.event_log,
        )
        clusters = _parse_json_array(runtime.result.text)

        out: list[BriefCluster] = []
        for c in clusters[:5]:
            indices = c.get("item_indices", [])
            cluster_items = [items[i] for i in indices if 0 <= i < len(items)]
            out.append(
                BriefCluster(
                    label=c.get("label", ""),
                    items=cluster_items,
                    relevance_score=float(c.get("relevance_score", 0)),
                    charter_tags=c.get("charter_tags", []),
                )
            )
        # Pad to exactly 5 if LLM returned fewer
        while len(out) < 5:
            out.append(BriefCluster(label=f"Cluster {len(out) + 1}"))
        return out[:5]

    def _generate_bullets(
        self,
        clusters: list[BriefCluster],
        items: list[SourceItem],
        charters: list[str],
    ) -> list[BriefItem]:
        """Generate one bullet per cluster."""
        bullets: list[BriefItem] = []
        for cluster in clusters:
            if not cluster.items:
                continue
            excerpts = "\n---\n".join(
                f"[{it.title}] ({it.url})\n{it.content[:600]}" for it in cluster.items[:4]
            )
            runtime = generate_with_prompt(
                self.provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="research.brief.bullet",
                variables={
                    "charters": ", ".join(charters),
                    "cluster_label": cluster.label,
                    "excerpts": excerpts,
                },
                tools=[],
                request_text=f"Write a research brief bullet for cluster {cluster.label}",
                context_text=excerpts,
                callsite="research.brief.bullet",
                event_log=self.event_log,
            )
            parsed = _parse_json_object(runtime.result.text)
            bullets.append(
                BriefItem(
                    headline=parsed.get("headline", cluster.label),
                    summary=parsed.get("summary", ""),
                    so_what=parsed.get("so_what", ""),
                    confidence=float(parsed.get("confidence", 0.5)),
                    citations=parsed.get("citations", []),
                    charter_tags=parsed.get("charter_tags", cluster.charter_tags),
                )
            )
        return bullets[:5]

    def _compute_delta(
        self, previous: DailyBrief, current_bullets: list[BriefItem]
    ) -> CompetitiveDelta:
        """Compare current and previous briefs."""
        prev_headlines = [b.headline for b in previous.items]
        curr_headlines = [b.headline for b in current_bullets]
        context_text = (
            f"Previous headlines: {json.dumps(prev_headlines)}\n"
            f"Current headlines: {json.dumps(curr_headlines)}"
        )
        runtime = generate_with_prompt(
            self.provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="research.brief.delta",
            variables={
                "prev_headlines": json.dumps(prev_headlines),
                "curr_headlines": json.dumps(curr_headlines),
            },
            tools=[],
            request_text="Compare previous and current brief headlines",
            context_text=context_text,
            callsite="research.brief.delta",
            event_log=self.event_log,
        )
        parsed = _parse_json_object(runtime.result.text)
        return CompetitiveDelta(
            new_entries=parsed.get("new_entries", curr_headlines),
            dropped_entries=parsed.get("dropped_entries", []),
            why_it_matters=parsed.get("why_it_matters", ""),
        )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_brief_markdown(brief: DailyBrief) -> str:
    """Render a DailyBrief as markdown."""
    lines = [
        f"# What Matters — {brief.date}",
        "",
        f"*Sources scanned: {brief.source_count} | Charters: {', '.join(brief.charters)}*",
        "",
    ]
    for i, item in enumerate(brief.items, 1):
        lines.append(f"## {i}. {item.headline}")
        lines.append("")
        lines.append(item.summary)
        lines.append("")
        lines.append(f"**So what:** {item.so_what}")
        lines.append("")
        lines.append(f"**Confidence:** {item.confidence:.0%}")
        if item.citations:
            lines.append("")
            lines.append("**Sources:**")
            for cite in item.citations:
                lines.append(f"- {cite}")
        if item.charter_tags:
            lines.append("")
            lines.append(f"*Tags: {', '.join(item.charter_tags)}*")
        lines.append("")

    if brief.delta:
        lines.append("---")
        lines.append("")
        lines.append("## Competitive Intel Delta")
        lines.append("")
        if brief.delta.new_entries:
            lines.append("**New this run:**")
            for e in brief.delta.new_entries:
                lines.append(f"- {e}")
            lines.append("")
        if brief.delta.dropped_entries:
            lines.append("**Dropped from previous:**")
            for e in brief.delta.dropped_entries:
                lines.append(f"- {e}")
            lines.append("")
        if brief.delta.why_it_matters:
            lines.append(f"**Why it matters now:** {brief.delta.why_it_matters}")
            lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# JSON parsing helpers
# ---------------------------------------------------------------------------

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```")


def _clean_json_text(text: str) -> str:
    m = _JSON_FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    return text.strip()


def _parse_json_array(text: str) -> list[dict[str, Any]]:
    try:
        return json.loads(_clean_json_text(text))
    except (json.JSONDecodeError, TypeError):
        return []


def _parse_json_object(text: str) -> dict[str, Any]:
    try:
        return json.loads(_clean_json_text(text))
    except (json.JSONDecodeError, TypeError):
        return {}
