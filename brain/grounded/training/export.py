"""Export training datasets to JSONL."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def export_jsonl(
    dataset: list[dict[str, Any]],
    output_path: Path,
) -> int:
    """Export dataset to JSONL file. Returns number of records written."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        for record in dataset:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return len(dataset)


def export_supervised(
    dataset: list[dict[str, Any]],
    output_path: Path,
    *,
    min_score: float = 0.5,
) -> int:
    """Export high-quality examples as supervised training data."""
    filtered = [d for d in dataset if d.get("score", 0) >= min_score]
    examples = []
    for d in filtered:
        examples.append(
            {
                "messages": [
                    {"role": "user", "content": d["prompt"]},
                    {"role": "assistant", "content": d["final_answer"]},
                ],
                "metadata": {
                    "task_family": d.get("task_family", ""),
                    "score": d.get("score", 0.0),
                },
            }
        )
    return export_jsonl(examples, output_path)


def export_reward_labeled(
    dataset: list[dict[str, Any]],
    output_path: Path,
) -> int:
    """Export all examples with reward labels for RL training."""
    labeled = []
    for d in dataset:
        labeled.append(
            {
                "prompt": d["prompt"],
                "completion": d["final_answer"],
                "reward": d.get("score", 0.0),
                "task_family": d.get("task_family", ""),
                "search_count": d.get("search_count", 0),
            }
        )
    return export_jsonl(labeled, output_path)
