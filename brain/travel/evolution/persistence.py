"""Run artifact persistence for travel Mind Evolution."""

from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
from typing import Any, Sequence

from brain.travel.evolution.types import Candidate, IslandState, RunStats


def ensure_run_dir(base_dir: Path, run_id: str) -> Path:
    """Create and return run artifact directory."""

    run_dir = Path(base_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def write_best_solution(run_dir: Path, best: Candidate) -> Path:
    """Write best solution text and metadata summary."""

    path = Path(run_dir) / "best_solution.txt"
    path.write_text(best.solution_text + "\n", encoding="utf-8")
    meta_path = Path(run_dir) / "best_solution.json"
    meta_path.write_text(json.dumps(candidate_to_dict(best), indent=2), encoding="utf-8")
    return path


def write_run_stats(run_dir: Path, stats: RunStats) -> Path:
    """Write run stats JSON artifact."""

    path = Path(run_dir) / "run_stats.json"
    path.write_text(json.dumps(stats.to_dict(), indent=2), encoding="utf-8")
    return path


def write_trace_events(run_dir: Path, trace_events: Sequence[dict[str, Any]]) -> Path:
    """Write per-run trace events as JSONL."""

    path = Path(run_dir) / "trace.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        for row in trace_events:
            handle.write(json.dumps(row, ensure_ascii=True) + "\n")
    return path


def write_population_dump(run_dir: Path, islands: Sequence[IslandState]) -> Path:
    """Write optional population dump JSON for debugging and audits."""

    payload = {
        "islands": [
            {
                "island_id": island.island_id,
                "generation": island.generation,
                "population": [candidate_to_dict(cand) for cand in island.population],
            }
            for island in islands
        ]
    }
    path = Path(run_dir) / "population_dump.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def candidate_to_dict(candidate: Candidate) -> dict[str, Any]:
    """Convert candidate dataclass to JSON-safe dict."""

    payload = asdict(candidate)
    payload["parents"] = list(candidate.parents)
    return payload
