"""Scorecard generation from runtime events."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from brain.state import EventLog


@dataclass
class Scorecard:
    total_events: int
    event_type_counts: dict[str, int]
    failure_rate: float
    recursive_budget_block_rate: float = 0.0
    recursive_budget_block_count: int = 0
    eval_scores: dict[str, float] = field(default_factory=dict)
    """Mean eval score per evaluator name, e.g. {"faithfulness": 0.83, "retrieval_quality": 0.76}."""  # noqa: E501


class ScorecardBuilder:
    def __init__(self, event_log: EventLog):
        self.event_log = event_log

    def build(self, limit: int = 1000) -> Scorecard:
        rows = self.event_log.get_recent_events(limit=limit)
        total = len(rows)
        counts = Counter(r.get("event_type", "unknown") for r in rows)
        failed = sum(1 for r in rows if r.get("status") in {"failed", "blocked", "rejected"})
        failure_rate = (failed / total) if total else 0.0
        recursive_budget_block_count = self._aggregate_recursive_budget_blocks(rows)
        recursive_budget_block_rate = recursive_budget_block_count / total if total else 0.0

        eval_scores = self._aggregate_eval_scores(rows)

        return Scorecard(
            total_events=total,
            event_type_counts=dict(counts),
            failure_rate=failure_rate,
            recursive_budget_block_rate=recursive_budget_block_rate,
            recursive_budget_block_count=recursive_budget_block_count,
            eval_scores=eval_scores,
        )

    def to_markdown(self, scorecard: Scorecard, out_path: Path) -> Path:
        lines = [
            "# Runtime Scorecard",
            "",
            f"- Total events: `{scorecard.total_events}`",
            f"- Failure rate: `{scorecard.failure_rate:.2%}`",
            f"- Recursive budget blocks: `{scorecard.recursive_budget_block_count}` (`{scorecard.recursive_budget_block_rate:.2%}`)",  # noqa: E501
            "",
            "## Event Types",
            "",
        ]
        for name, count in sorted(
            scorecard.event_type_counts.items(), key=lambda kv: kv[1], reverse=True
        ):
            lines.append(f"- {name}: {count}")

        if scorecard.eval_scores:
            lines += [
                "",
                "## Eval Scores",
                "",
                "| Evaluator | Mean Score |",
                "|---|---|",
            ]
            for eval_name, mean in sorted(scorecard.eval_scores.items()):
                bar = _score_bar(mean)
                lines.append(f"| {eval_name} | {mean:.2f} {bar} |")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(lines), encoding="utf-8")
        return out_path

    # ------------------------------------------------------------------

    @staticmethod
    def _aggregate_eval_scores(rows: list[dict]) -> dict[str, float]:
        """Compute mean score per evaluator from eval.* events."""
        buckets: dict[str, list[float]] = defaultdict(list)

        for row in rows:
            event_type = row.get("event_type", "")
            if not event_type.startswith("eval."):
                continue

            # evaluator name is the suffix after "eval."
            eval_name = event_type[len("eval.") :]

            outputs_raw = row.get("outputs_json") or row.get("outputs") or ""
            if isinstance(outputs_raw, str):
                try:
                    outputs = json.loads(outputs_raw)
                except (json.JSONDecodeError, ValueError):
                    continue
            elif isinstance(outputs_raw, dict):
                outputs = outputs_raw
            else:
                continue

            score = outputs.get("score")
            if score is not None:
                try:
                    buckets[eval_name].append(float(score))
                except (TypeError, ValueError):
                    pass

        return {name: round(sum(vals) / len(vals), 4) for name, vals in buckets.items() if vals}

    @staticmethod
    def _aggregate_recursive_budget_blocks(rows: list[dict]) -> int:
        count = 0
        for row in rows:
            outputs_raw = row.get("outputs_json") or row.get("outputs") or ""
            if isinstance(outputs_raw, str):
                try:
                    outputs = json.loads(outputs_raw)
                except (json.JSONDecodeError, ValueError):
                    continue
            elif isinstance(outputs_raw, dict):
                outputs = outputs_raw
            else:
                continue
            if bool(outputs.get("has_recursive_budget_block")):
                try:
                    count += int(outputs.get("recursive_budget_block_count", 1) or 1)
                except (TypeError, ValueError):
                    count += 1
        return count


def _score_bar(score: float, width: int = 10) -> str:
    """Return a tiny ASCII progress bar for a score in [0, 1]."""
    filled = round(score * width)
    return "█" * filled + "░" * (width - filled)
