"""Dataset-level analysis for AutoData runs.

The AutoData paper's "Future Directions" section calls out dataset-level
analysis as planned but unimplemented: diversity, interaction with existing
datasets, batched analysis. This module implements the diversity slice — it
reads ``accepted.jsonl`` from a run directory and emits structured stats:

  • Source coverage (distinct sources / total)
  • Question-type histogram
  • Reasoning-skill tag histogram (multi-label)
  • Rubric-criterion-name histogram
  • Near-duplicate question detection via token Jaccard similarity
  • Effective dataset size after collapsing near-duplicates

No LLM calls; pure analysis over the accepted JSONL.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Models


@dataclass
class NearDuplicateGroup:
    """A cluster of questions whose pairwise Jaccard exceeds the threshold."""

    representative_idx: int
    member_indices: list[int]
    representative_question: str
    member_questions: list[str]
    max_similarity: float


@dataclass
class DiversityReport:
    total_items: int
    distinct_sources: int
    source_coverage: float
    """``distinct_sources / total_items``; 1.0 means every item came from a unique source."""

    question_type_counts: dict[str, int] = field(default_factory=dict)
    reasoning_skill_counts: dict[str, int] = field(default_factory=dict)
    rubric_criterion_counts: dict[str, int] = field(default_factory=dict)

    near_duplicate_groups: list[NearDuplicateGroup] = field(default_factory=list)
    near_duplicate_threshold: float = 0.85
    effective_size: int = 0
    """``total_items - sum(len(group.member_indices) - 1 for group in near_duplicate_groups)``."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_items": self.total_items,
            "distinct_sources": self.distinct_sources,
            "source_coverage": round(self.source_coverage, 4),
            "question_type_counts": dict(self.question_type_counts),
            "reasoning_skill_counts": dict(self.reasoning_skill_counts),
            "rubric_criterion_counts": dict(self.rubric_criterion_counts),
            "near_duplicate_threshold": self.near_duplicate_threshold,
            "near_duplicate_group_count": len(self.near_duplicate_groups),
            "near_duplicate_pairs": [
                {
                    "representative_idx": g.representative_idx,
                    "member_indices": g.member_indices,
                    "representative_question": g.representative_question,
                    "member_questions": g.member_questions,
                    "max_similarity": round(g.max_similarity, 4),
                }
                for g in self.near_duplicate_groups
            ],
            "effective_size": self.effective_size,
        }


# ──────────────────────────────────────────────────────────────────────────────
# Loading


def iter_accepted_items(run_dir: Path) -> Iterator[dict[str, Any]]:
    """Yield each accepted item from a run directory's accepted.jsonl."""

    accepted_path = run_dir / "accepted.jsonl"
    if not accepted_path.exists():
        return iter(())
    with accepted_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                logger.warning("skipping malformed line in %s", accepted_path)
                continue


# ──────────────────────────────────────────────────────────────────────────────
# Tokenization & similarity


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall((text or "").lower()))


def jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    if union == 0:
        return 0.0
    return inter / union


def detect_near_duplicates(
    questions: list[str], *, threshold: float = 0.85
) -> list[NearDuplicateGroup]:
    """Greedy single-pass clustering by token Jaccard.

    O(n^2) — fine for AutoData run sizes (typically tens to low thousands).
    Each item is added to the *first* existing cluster it exceeds the
    threshold against, keeping the cluster representative as the lowest
    index.
    """

    if threshold <= 0.0 or threshold > 1.0:
        raise ValueError("threshold must be in (0, 1]")

    token_sets = [_tokens(q) for q in questions]
    clusters: list[dict[str, Any]] = []  # {rep_idx, members, max_sim}

    for i, tokens_i in enumerate(token_sets):
        attached = False
        for cluster in clusters:
            rep_tokens = token_sets[cluster["rep_idx"]]
            sim = jaccard(tokens_i, rep_tokens)
            if sim >= threshold:
                cluster["members"].append(i)
                cluster["max_sim"] = max(cluster["max_sim"], sim)
                attached = True
                break
        if not attached:
            clusters.append({"rep_idx": i, "members": [i], "max_sim": 1.0})

    groups: list[NearDuplicateGroup] = []
    for cluster in clusters:
        if len(cluster["members"]) > 1:
            members = cluster["members"]
            groups.append(
                NearDuplicateGroup(
                    representative_idx=cluster["rep_idx"],
                    member_indices=members,
                    representative_question=questions[cluster["rep_idx"]],
                    member_questions=[questions[m] for m in members],
                    max_similarity=cluster["max_sim"],
                )
            )
    return groups


# ──────────────────────────────────────────────────────────────────────────────
# Top-level analysis


def analyze_run(
    run_dir: Path,
    *,
    near_duplicate_threshold: float = 0.85,
) -> DiversityReport:
    """Compute a :class:`DiversityReport` for a single AutoData run directory."""

    items = list(iter_accepted_items(run_dir))
    total = len(items)
    if total == 0:
        return DiversityReport(
            total_items=0,
            distinct_sources=0,
            source_coverage=0.0,
            near_duplicate_threshold=near_duplicate_threshold,
            effective_size=0,
        )

    sources = {item.get("source_id") or "" for item in items}
    sources.discard("")
    qtype_counts = Counter(
        str(item.get("question_type") or "unknown") for item in items
    )
    skill_counts: Counter[str] = Counter()
    for item in items:
        skills = item.get("reasoning_skills") or []
        if isinstance(skills, list):
            skill_counts.update(str(s).strip() for s in skills if str(s).strip())
    criterion_counts: Counter[str] = Counter()
    for item in items:
        rubric = item.get("rubric") or []
        if isinstance(rubric, list):
            criterion_counts.update(
                str(c.get("name") or "").strip().lower()
                for c in rubric
                if isinstance(c, dict) and c.get("name")
            )

    questions = [str(item.get("question") or "") for item in items]
    near_groups = detect_near_duplicates(
        questions, threshold=near_duplicate_threshold
    )
    duplicates_collapsed = sum(
        len(g.member_indices) - 1 for g in near_groups
    )
    effective = total - duplicates_collapsed

    return DiversityReport(
        total_items=total,
        distinct_sources=len(sources),
        source_coverage=len(sources) / total if total else 0.0,
        question_type_counts=dict(qtype_counts),
        reasoning_skill_counts=dict(skill_counts),
        rubric_criterion_counts=dict(criterion_counts),
        near_duplicate_groups=near_groups,
        near_duplicate_threshold=near_duplicate_threshold,
        effective_size=effective,
    )


__all__ = [
    "DiversityReport",
    "NearDuplicateGroup",
    "analyze_run",
    "detect_near_duplicates",
    "iter_accepted_items",
    "jaccard",
]
