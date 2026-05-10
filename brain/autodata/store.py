"""Persist AutoData results to disk and the SecondBrain event log.

Layout:

    state/autodata/<run_id>/
        index.json          # run-level summary
        sources.jsonl       # one AutoDataResult per line (full per-round trace)
        accepted.jsonl      # one accepted QA item per line
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .contracts import AutoDataResult, result_to_dict

logger = logging.getLogger(__name__)


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


class AutoDataStore:
    """JSONL-based persistence for AutoData runs.

    The store is append-only — every call to :meth:`save_result` appends to
    ``sources.jsonl``, and accepted items also append to ``accepted.jsonl``.
    """

    def __init__(self, root: Path, run_id: str | None = None):
        self.root = Path(root)
        self.run_id = run_id or _utcnow()
        self.run_dir = self.root / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.sources_path = self.run_dir / "sources.jsonl"
        self.accepted_path = self.run_dir / "accepted.jsonl"
        self.index_path = self.run_dir / "index.json"

    def save_result(self, result: AutoDataResult) -> None:
        payload = result_to_dict(result)
        with self.sources_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

        if result.accepted and result.accepted_item is not None:
            item = result.accepted_item
            with self.accepted_path.open("a", encoding="utf-8") as f:
                f.write(
                    json.dumps(
                        {
                            "source_id": result.source_id,
                            "source_title": result.source_title,
                            "question": item.question,
                            "context": item.context,
                            "reference_answer": item.reference_answer,
                            "rubric": [c.model_dump() for c in item.rubric.criteria],
                            "question_type": item.question_type,
                            "reasoning_skills": item.reasoning_skills,
                            "rounds_to_accept": result.final_accepted_round,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    def write_index(self, results: Iterable[AutoDataResult]) -> None:
        results = list(results)
        accepted = [r for r in results if r.accepted]
        index = {
            "run_id": self.run_id,
            "total_sources": len(results),
            "accepted": len(accepted),
            "acceptance_rate": (len(accepted) / len(results)) if results else 0.0,
            "accepted_path": str(self.accepted_path),
            "sources_path": str(self.sources_path),
        }
        self.index_path.write_text(
            json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8"
        )


__all__ = ["AutoDataStore"]
