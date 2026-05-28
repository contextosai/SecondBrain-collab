"""Render and persist the ranked outcome board — the "aha" surface.

``build_brief`` mines, **upserts every candidate into the ledger** (so the board
is durable and idempotent), then returns the top cards still worth acting on
(shipped / rejected / parked items drop off). ``render_cards`` formats them as
the Aha-Card layout: insight, evidence, ready artifact, risk, next action.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from brain.outcomes import miner
from brain.outcomes.ledger import OutcomeLedger
from brain.outcomes.schemas import Outcome

# Items the human has already disposed of shouldn't crowd the live board.
_OFF_BOARD = frozenset({"shipped", "rejected", "parked"})


def build_brief(
    vault_dir: str | Path,
    ledger: OutcomeLedger,
    *,
    operator_ctx: dict[str, Any] | None = None,
    comms: dict[str, Any] | None = None,
    today: date | None = None,
    top: int = 3,
) -> list[Outcome]:
    """Mine → persist all → return the top live cards."""
    today = today or date.today()
    mined = miner.mine(vault_dir, operator_ctx=operator_ctx, comms=comms, today=today)
    stored = [ledger.upsert(o) for o in mined]
    live = [o for o in stored if o.status not in _OFF_BOARD]
    return live[:top]


def render_card(o: Outcome, index: int) -> str:
    lines: list[str] = []
    badge = "" if o.status == "proposed" else f" [{o.status}]"
    lines.append(f"## {index}. {o.title}{badge}")
    lines.append(f"*score {o.score} · {o.category} · id {o.outcome_id}*")
    lines.append("")
    lines.append(f"**Why now:** {o.why_now}")
    if o.evidence:
        lines.append("")
        lines.append("**Evidence:**")
        for ev in o.evidence:
            lines.append(f"- `{ev.ref}` — {ev.detail}")
    lines.append("")
    lines.append(f"**Suggested action:** {o.suggested_action}")
    meta_bits = []
    if o.expected_value:
        meta_bits.append(f"**Expected value:** {o.expected_value}")
    if o.success_metric:
        meta_bits.append(f"**Success metric:** {o.success_metric}")
    if meta_bits:
        lines.append("")
        lines.append("  ·  ".join(meta_bits))
    if o.risk:
        lines.append("")
        lines.append(f"**Risk:** {o.risk}")
    for art in o.artifacts:
        lines.append("")
        lines.append(f"**Ready artifact — {art.kind}: {art.title}**")
        lines.append("")
        for ln in art.body.splitlines():
            lines.append(f"> {ln}")
    lines.append("")
    lines.append(f"**Next:** {o.next_step}")
    return "\n".join(lines)


def render_cards(outcomes: list[Outcome], *, today: date | None = None) -> str:
    today = today or date.today()
    if not outcomes:
        return (
            f"# Aha Brief — {today.isoformat()}\n\n"
            "No high-leverage outcomes surfaced. Either the loops are genuinely "
            "closed, or there's nothing dated/drafted to act on. Run "
            "`sb outcome mine` to inspect raw signals."
        )
    parts = [f"# Aha Brief — {today.isoformat()}", ""]
    parts.append(
        f"The {len(outcomes)} highest-leverage outcomes worth acting on today — "
        "each with evidence, a ready artifact where one exists, and a next step."
    )
    parts.append("")
    for i, o in enumerate(outcomes, 1):
        parts.append(render_card(o, i))
        parts.append("\n---\n")
    return "\n".join(parts).rstrip()


def write_brief_to_vault(text: str, *, today: date | None = None) -> str:
    """Persist the rendered board to vault/00_inbox/briefs/YYYY-MM-DD-aha.md."""
    from brain.config import get_vault_dir

    today = today or date.today()
    now_iso = datetime.now(timezone.utc).isoformat()
    frontmatter = "\n".join(
        [
            "---",
            f"date: {today.isoformat()}",
            "type: brief",
            "brief_type: aha",
            f"created_at: {now_iso}",
            "tags: [sb/brief/aha]",
            "---",
            "",
        ]
    )
    target_dir = Path(get_vault_dir()) / "00_inbox" / "briefs"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{today.isoformat()}-aha.md"
    target.write_text(frontmatter + text + "\n", encoding="utf-8")
    return str(target)
