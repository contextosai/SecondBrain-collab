"""Scored evidence ingestion and edit proposal helpers for skill optimization."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Literal

import yaml

from brain.skills.models import SkillManifest

SCHEMA_VERSION = "secondbrain.skill_edit_proposal.v1"
IMPROVEMENTS_HEADING = "## Evidence-Grounded Improvements"
EvidenceKind = Literal["failure", "success", "unscored"]


@dataclass(frozen=True)
class SkillEvidenceRecord:
    """One scored rollout, replay, benchmark, or verifier record."""

    task_id: str
    score: float | None
    normalized_score: float | None
    feedback: str
    source_path: str
    raw: dict[str, Any]

    @classmethod
    def from_mapping(
        cls,
        payload: dict[str, Any],
        *,
        source_path: str,
        index: int,
    ) -> "SkillEvidenceRecord":
        score = _score_from_payload(payload)
        max_score = _optional_float(
            payload.get("max_score") or payload.get("score_max") or payload.get("total")
        )
        normalized = None
        if score is not None:
            normalized = score / max_score if max_score and max_score > 0 else score
            normalized = max(0.0, min(1.0, normalized))
        task_id = str(
            payload.get("task_id")
            or payload.get("case_id")
            or payload.get("id")
            or f"{Path(source_path).name}:{index}"
        )
        return cls(
            task_id=task_id,
            score=score,
            normalized_score=normalized,
            feedback=_feedback_from_payload(payload),
            source_path=source_path,
            raw=dict(payload),
        )


@dataclass(frozen=True)
class EvidencePattern:
    """A repeated failure or success pattern mined from evidence."""

    source_type: EvidenceKind
    text: str
    support_count: int
    case_ids: list[str]
    average_score: float | None
    rank_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "text": self.text,
            "support_count": self.support_count,
            "case_ids": self.case_ids,
            "average_score": round(self.average_score, 6)
            if self.average_score is not None
            else None,
            "rank_score": round(self.rank_score, 6),
        }


def load_skill_evidence(paths: Iterable[Path]) -> list[SkillEvidenceRecord]:
    """Load skill optimization evidence from JSON, JSONL, or YAML files."""
    records: list[SkillEvidenceRecord] = []
    for path in paths:
        resolved = path.expanduser().resolve()
        raw_items = _load_raw_items(resolved)
        for index, item in enumerate(raw_items):
            if isinstance(item, dict):
                records.append(
                    SkillEvidenceRecord.from_mapping(
                        item,
                        source_path=str(resolved),
                        index=index,
                    )
                )
    return records


def summarize_skill_evidence(
    records: Iterable[SkillEvidenceRecord],
    *,
    failure_threshold: float = 0.8,
    success_threshold: float = 0.95,
) -> dict[str, Any]:
    """Return deterministic aggregate stats for scored skill evidence."""
    items = list(records)
    scored = [record for record in items if record.normalized_score is not None]
    failures = [
        record
        for record in scored
        if (record.normalized_score is not None and record.normalized_score < failure_threshold)
    ]
    successes = [
        record
        for record in scored
        if (record.normalized_score is not None and record.normalized_score >= success_threshold)
    ]
    unscored = [record for record in items if record.normalized_score is None]
    average_score = (
        sum(float(record.normalized_score) for record in scored) / len(scored) if scored else None
    )
    return {
        "total_records": len(items),
        "scored_records": len(scored),
        "failure_records": len(failures),
        "success_records": len(successes),
        "unscored_records": len(unscored),
        "average_score": round(average_score, 6) if average_score is not None else None,
        "failure_threshold": failure_threshold,
        "success_threshold": success_threshold,
        "source_paths": sorted({record.source_path for record in items}),
        "warnings": _evidence_warnings(items, scored, failures, successes),
    }


def rank_evidence_patterns(
    records: Iterable[SkillEvidenceRecord],
    *,
    failure_threshold: float = 0.8,
    success_threshold: float = 0.95,
) -> list[EvidencePattern]:
    """Group scored evidence into ranked failure and success patterns."""
    buckets: dict[tuple[EvidenceKind, str], list[SkillEvidenceRecord]] = {}
    for record in records:
        kind = _record_kind(
            record,
            failure_threshold=failure_threshold,
            success_threshold=success_threshold,
        )
        if kind == "unscored":
            continue
        text = _pattern_text(record, kind)
        buckets.setdefault((kind, text), []).append(record)

    patterns: list[EvidencePattern] = []
    for (kind, text), bucket in buckets.items():
        scores = [
            record.normalized_score for record in bucket if record.normalized_score is not None
        ]
        average_score = sum(float(score) for score in scores) / len(scores) if scores else None
        rank_score = _rank_score(
            kind=kind,
            support_count=len(bucket),
            average_score=average_score,
            failure_threshold=failure_threshold,
        )
        patterns.append(
            EvidencePattern(
                source_type=kind,
                text=text,
                support_count=len(bucket),
                case_ids=[record.task_id for record in bucket],
                average_score=average_score,
                rank_score=rank_score,
            )
        )
    return sorted(
        patterns,
        key=lambda pattern: (
            0 if pattern.source_type == "failure" else 1,
            -pattern.rank_score,
            pattern.text,
        ),
    )


def build_skill_edit_proposal(
    manifest: SkillManifest,
    *,
    skill_text: str,
    evidence: Iterable[SkillEvidenceRecord],
    edit_budget: int = 4,
    failure_threshold: float = 0.8,
    success_threshold: float = 0.95,
) -> dict[str, Any]:
    """Build a bounded patch proposal from scored evidence."""
    records = list(evidence)
    summary = summarize_skill_evidence(
        records,
        failure_threshold=failure_threshold,
        success_threshold=success_threshold,
    )
    patterns = rank_evidence_patterns(
        records,
        failure_threshold=failure_threshold,
        success_threshold=success_threshold,
    )
    selected = patterns[: max(0, edit_budget)]
    edits: list[dict[str, Any]] = []
    if selected:
        content = _proposal_markdown(
            manifest.name, selected, include_heading=IMPROVEMENTS_HEADING not in skill_text
        )
        edit: dict[str, Any] = {
            "op": "append" if IMPROVEMENTS_HEADING not in skill_text else "insert_after",
            "content": content,
            "source_type": "evidence_reflection",
            "support_count": sum(pattern.support_count for pattern in selected),
        }
        if IMPROVEMENTS_HEADING in skill_text:
            edit["target"] = IMPROVEMENTS_HEADING
        edits.append(edit)

    warnings = list(summary["warnings"])
    if not selected:
        warnings.append("no scored failure or success patterns were available for edit proposal")

    return {
        "schema_version": SCHEMA_VERSION,
        "skill": {
            "name": manifest.name,
            "path": str(manifest.path),
            "content_hash": manifest.content_hash,
        },
        "policy": {
            "edit_budget": edit_budget,
            "failure_threshold": failure_threshold,
            "success_threshold": success_threshold,
            "ranking": "failures first by support and score gap; successes by support",
        },
        "evidence_summary": summary,
        "ranked_patterns": [pattern.to_dict() for pattern in patterns],
        "selected_patterns": [pattern.to_dict() for pattern in selected],
        "patch": {
            "edits": edits,
        },
        "warnings": warnings,
    }


def _load_raw_items(path: Path) -> list[Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    raw = yaml.safe_load(text)
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("evidence", "cases", "records", "results", "rollouts"):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        return [raw]
    return []


def _score_from_payload(payload: dict[str, Any]) -> float | None:
    for key in ("score", "selection_score", "reward", "metric", "grade"):
        score = _optional_float(payload.get(key))
        if score is not None:
            return score
    verdict = payload.get("verdict")
    if isinstance(verdict, bool):
        return 1.0 if verdict else 0.0
    if isinstance(verdict, str):
        normalized = verdict.strip().lower()
        if normalized in {"pass", "passed", "success", "accepted"}:
            return 1.0
        if normalized in {"fail", "failed", "failure", "rejected"}:
            return 0.0
    return None


def _feedback_from_payload(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "failure_pattern",
        "pattern",
        "verifier_feedback",
        "feedback",
        "judge_feedback",
        "failure_reason",
        "error",
        "reason",
        "notes",
        "critique",
    ):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    if not parts:
        for key in ("expected", "actual"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(f"{key}: {value.strip()}")
    return _clean_text(" ".join(parts))


def _record_kind(
    record: SkillEvidenceRecord,
    *,
    failure_threshold: float,
    success_threshold: float,
) -> EvidenceKind:
    if record.normalized_score is None:
        return "unscored"
    if record.normalized_score < failure_threshold:
        return "failure"
    if record.normalized_score >= success_threshold:
        return "success"
    return "unscored"


def _pattern_text(record: SkillEvidenceRecord, kind: EvidenceKind) -> str:
    explicit = record.raw.get("failure_pattern") or record.raw.get("pattern")
    if isinstance(explicit, str) and explicit.strip():
        return _clean_text(explicit)
    if record.feedback:
        return _first_sentence(record.feedback)
    if kind == "failure":
        return "Low-scoring cases need explicit verifier-feedback handling."
    return "Successful cases show behavior worth preserving in the skill."


def _rank_score(
    *,
    kind: EvidenceKind,
    support_count: int,
    average_score: float | None,
    failure_threshold: float,
) -> float:
    if average_score is None:
        return float(support_count)
    if kind == "failure":
        gap = max(0.0, failure_threshold - average_score)
        return support_count + gap
    return support_count + max(0.0, average_score - failure_threshold)


def _proposal_markdown(
    skill_name: str,
    patterns: list[EvidencePattern],
    *,
    include_heading: bool,
) -> str:
    lines: list[str] = []
    if include_heading:
        lines.extend([IMPROVEMENTS_HEADING, ""])
    lines.append(f"Evidence-backed guidance for `{skill_name}`:")
    for pattern in patterns:
        label = "Failure" if pattern.source_type == "failure" else "Success"
        action = (
            "Action: handle this pattern explicitly before finalizing the task."
            if pattern.source_type == "failure"
            else "Preserve: keep this behavior explicit in future runs."
        )
        score = f"{pattern.average_score:.3f}" if pattern.average_score is not None else "unscored"
        lines.append(
            f"- {label} pattern ({pattern.support_count} case(s), avg score {score}): "
            f"{pattern.text} {action}"
        )
    return "\n".join(lines).rstrip() + "\n"


def _evidence_warnings(
    records: list[SkillEvidenceRecord],
    scored: list[SkillEvidenceRecord],
    failures: list[SkillEvidenceRecord],
    successes: list[SkillEvidenceRecord],
) -> list[str]:
    warnings: list[str] = []
    if not records:
        warnings.append("no evidence records were loaded")
    if records and not scored:
        warnings.append("no scored evidence records were loaded")
    if scored and not failures:
        warnings.append("no failure records below the threshold were found")
    if scored and not successes:
        warnings.append("no success records at or above the threshold were found")
    return warnings


def _first_sentence(value: str) -> str:
    cleaned = _clean_text(value)
    for separator in (". ", "\n", "; "):
        if separator in cleaned:
            return _clean_text(cleaned.split(separator, 1)[0])
    return cleaned


def _clean_text(value: str, *, max_len: int = 220) -> str:
    ascii_text = value.encode("ascii", "ignore").decode("ascii")
    cleaned = " ".join(ascii_text.replace("|", " ").split())
    cleaned = cleaned.strip(" -")
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "."
    return cleaned or "No verifier feedback provided."


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "IMPROVEMENTS_HEADING",
    "SCHEMA_VERSION",
    "EvidencePattern",
    "SkillEvidenceRecord",
    "build_skill_edit_proposal",
    "load_skill_evidence",
    "rank_evidence_patterns",
    "summarize_skill_evidence",
]
