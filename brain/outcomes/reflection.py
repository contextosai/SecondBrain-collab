"""Weekly reflection — close the lifecycle loop so the factory *learns*.

Without this, every ``sb aha`` is a fresh roll of the same dice: the ledger
remembers what happened, but the scorer never finds out which categories
actually shipped vs got rejected. This module reads the human-set lifecycle
(``shipped`` / ``rejected``) over a window and:

1. Summarises what happened (per status, per category, top shipped sender) —
   the human-readable reflection report.
2. Turns the shipped-vs-rejected ratio per category into a *damped* weight
   multiplier (Beta(2,2) prior, clamped to [0.5, 1.5]) — the scorer reads
   these weights from a JSON file under ``state_dir`` and applies them to
   ``strategic_value`` so future mining rebalances toward what you actually act on.

Closed-loop, but slow and safe: needs at least ``min_signal`` total outcomes per
category before it weighs in, and never zeros out a category.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain.outcomes.ledger import OutcomeLedger
from brain.outcomes.schemas import Outcome

# Beta prior — α=β=2 means "I haven't seen anything yet, treat it as 50/50".
# More confident priors would damp the learning more; this is a gentle nudge.
_PRIOR_ALPHA = 2.0
_PRIOR_BETA = 2.0
_WEIGHT_FLOOR = 0.5
_WEIGHT_CEIL = 1.5
_MIN_SIGNAL = 3  # minimum (shipped + rejected) before a category gets re-weighted


@dataclass(slots=True)
class CategoryStats:
    category: str
    proposed: int = 0
    accepted: int = 0
    shipped: int = 0
    rejected: int = 0
    parked: int = 0

    @property
    def signal_total(self) -> int:
        """Outcomes the human actually decided on (shipped or rejected)."""
        return self.shipped + self.rejected

    @property
    def ship_rate(self) -> float | None:
        if self.signal_total == 0:
            return None
        return round(self.shipped / self.signal_total, 3)


@dataclass(slots=True)
class ReflectionReport:
    since_iso: str
    until_iso: str
    days: int
    total: int
    by_status: dict[str, int] = field(default_factory=dict)
    by_category: list[CategoryStats] = field(default_factory=list)
    top_shipped_senders: list[tuple[str, int]] = field(default_factory=list)
    notable: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "since": self.since_iso,
            "until": self.until_iso,
            "days": self.days,
            "total": self.total,
            "by_status": dict(self.by_status),
            "by_category": [
                {
                    "category": c.category,
                    "proposed": c.proposed,
                    "accepted": c.accepted,
                    "shipped": c.shipped,
                    "rejected": c.rejected,
                    "parked": c.parked,
                    "signal_total": c.signal_total,
                    "ship_rate": c.ship_rate,
                }
                for c in self.by_category
            ],
            "top_shipped_senders": [{"sender": s, "count": n} for s, n in self.top_shipped_senders],
            "notable": list(self.notable),
        }


# ---------------------------------------------------------------------------


def _is_in_window(o: Outcome, since: datetime) -> bool:
    try:
        updated = datetime.fromisoformat((o.updated_at or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return updated >= since


def _sender_from_outcome(o: Outcome) -> str | None:
    """For a mail outcome, return the sender display name if extractable."""
    if not o.source_key.startswith("mail:"):
        return None
    # The miner formats the title as "Reply/handle: <subject> — <from_name>".
    if "—" in o.title:
        return o.title.rsplit("—", 1)[-1].strip()
    return None


def summarize(ledger: OutcomeLedger, *, days: int = 7) -> ReflectionReport:
    """Aggregate ledger state in the last ``days`` (by ``updated_at``)."""
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=max(1, days))
    rows = ledger.list(limit=10000)
    in_window = [o for o in rows if _is_in_window(o, since)]

    by_status: Counter[str] = Counter(o.status for o in in_window)
    by_cat: dict[str, CategoryStats] = {}
    for o in in_window:
        cs = by_cat.setdefault(o.category, CategoryStats(category=o.category))
        # Cheap one-liner instead of a chained match — mypy/ruff happy.
        setattr(cs, o.status, getattr(cs, o.status, 0) + 1)

    shipped_senders = Counter(
        s for s in (_sender_from_outcome(o) for o in in_window if o.status == "shipped") if s
    )

    notable: list[str] = []
    for cat in by_cat.values():
        if cat.signal_total >= _MIN_SIGNAL and cat.ship_rate is not None:
            if cat.ship_rate >= 0.75:
                notable.append(
                    f"'{cat.category}' is shipping at {int(cat.ship_rate * 100)}% "
                    f"({cat.shipped}/{cat.signal_total}) — keep prioritising it."
                )
            elif cat.ship_rate <= 0.25:
                notable.append(
                    f"'{cat.category}' is shipping at only {int(cat.ship_rate * 100)}% "
                    f"({cat.shipped}/{cat.signal_total}) — consider down-weighting."
                )
    if by_status.get("proposed", 0) >= 10 and by_status.get("shipped", 0) == 0:
        notable.append(
            f"{by_status['proposed']} cards proposed, none shipped — the board may be noisy "
            "or you're not acting on it; reject what's not worth doing so the factory learns."
        )

    return ReflectionReport(
        since_iso=since.isoformat(),
        until_iso=now.isoformat(),
        days=days,
        total=len(in_window),
        by_status=dict(by_status),
        by_category=sorted(by_cat.values(), key=lambda c: -c.signal_total),
        top_shipped_senders=shipped_senders.most_common(5),
        notable=notable,
    )


# ---------------------------------------------------------------------------
# Learning: shipped/rejected ratio → smoothed strategic_value multiplier
# ---------------------------------------------------------------------------


def learn_category_weights(
    report: ReflectionReport,
    *,
    prior: dict[str, float] | None = None,
    min_signal: int = _MIN_SIGNAL,
) -> dict[str, float]:
    """Turn shipped/rejected counts per category into a damped weight multiplier.

    Math: ``rate = (shipped + α) / (shipped + rejected + α + β)`` with α=β=2 (a
    Beta(2,2) prior that treats no evidence as 50/50). The weight maps a 0.5
    rate to 1.0 and scales linearly to [0.5, 1.5]. Categories below
    ``min_signal`` keep their prior weight (default 1.0).
    """
    weights: dict[str, float] = dict(prior or {})
    for cat in report.by_category:
        prior_w = weights.get(cat.category, 1.0)
        if cat.signal_total < min_signal:
            weights[cat.category] = prior_w
            continue
        smoothed = (cat.shipped + _PRIOR_ALPHA) / (cat.signal_total + _PRIOR_ALPHA + _PRIOR_BETA)
        new_w = _WEIGHT_FLOOR + (_WEIGHT_CEIL - _WEIGHT_FLOOR) * smoothed
        weights[cat.category] = round(new_w, 3)
    return weights


# ---------------------------------------------------------------------------
# Weights persistence (read by scorer, written by `sb outcome reflect --apply`)
# ---------------------------------------------------------------------------


def weights_path(state_dir: str | Path) -> Path:
    return Path(state_dir) / "outcome_weights.json"


def load_weights(state_dir: str | Path) -> dict[str, float]:
    p = weights_path(state_dir)
    if not p.exists():
        return {}
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    weights = payload.get("weights")
    if not isinstance(weights, dict):
        return {}
    # Clamp + coerce — never let a corrupt file inject extreme values.
    out: dict[str, float] = {}
    for k, v in weights.items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        out[str(k)] = max(_WEIGHT_FLOOR, min(_WEIGHT_CEIL, f))
    return out


def save_weights(state_dir: str | Path, weights: dict[str, float]) -> Path:
    p = weights_path(state_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "weights": {k: round(float(v), 3) for k, v in weights.items()},
    }
    p.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render(report: ReflectionReport, *, weights: dict[str, float] | None = None) -> str:
    """Human-readable reflection markdown."""
    weights = weights or {}
    lines = [
        f"# Reflection — last {report.days} days",
        f"*period: {report.since_iso[:10]} → {report.until_iso[:10]}; {report.total} outcome(s) touched*",
        "",
    ]
    if not report.total:
        lines.append("_No outcomes were created or moved through their lifecycle in this window._")
        lines.append("")
        lines.append(
            "Tip: review the live board (`sb aha`), then `sb outcome ship <id>` or "
            "`sb outcome reject <id> --note '…'` so the factory has signal to learn from."
        )
        return "\n".join(lines)

    lines.append("## By status")
    for st in ("proposed", "accepted", "shipped", "rejected", "parked"):
        n = report.by_status.get(st, 0)
        if n:
            lines.append(f"- **{st}**: {n}")
    lines.append("")
    lines.append("## By category")
    lines.append(
        "| category | proposed | accepted | shipped | rejected | parked | ship-rate | weight |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for c in report.by_category:
        rate = f"{int(c.ship_rate * 100)}%" if c.ship_rate is not None else "—"
        w = weights.get(c.category, 1.0)
        lines.append(
            f"| {c.category} | {c.proposed} | {c.accepted} | {c.shipped} | "
            f"{c.rejected} | {c.parked} | {rate} | {w:g} |"
        )
    lines.append("")
    if report.top_shipped_senders:
        lines.append("## Top shipped senders")
        for s, n in report.top_shipped_senders:
            lines.append(f"- {s} — {n}")
        lines.append("")
    if report.notable:
        lines.append("## Patterns to act on")
        for note in report.notable:
            lines.append(f"- {note}")
        lines.append("")
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# Vault sink — keep the reflection durable, in markdown
# ---------------------------------------------------------------------------


_SLUG_RE = re.compile(r"\W+")


def write_to_vault(text: str, *, when: datetime | None = None) -> str:
    """Persist the reflection under vault/00_inbox/briefs/YYYY-MM-DD-reflection.md."""
    from brain.config import get_vault_dir

    when = when or datetime.now(timezone.utc)
    target_dir = Path(get_vault_dir()) / "00_inbox" / "briefs"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{when.date().isoformat()}-reflection.md"
    frontmatter = "\n".join(
        [
            "---",
            f"date: {when.date().isoformat()}",
            "type: brief",
            "brief_type: reflection",
            f"created_at: {when.isoformat()}",
            "tags: [sb/brief/reflection]",
            "---",
            "",
        ]
    )
    target.write_text(frontmatter + text + "\n", encoding="utf-8")
    return str(target)
