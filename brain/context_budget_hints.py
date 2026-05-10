"""Context-budget rank hints derived from context doctor diagnostics."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from brain.config import get_state_dir
from brain.utils.atomic_write import atomic_write_json


SCHEMA_VERSION = "1.0"
DEFAULT_HINT_WEIGHT = 0.55
MANAGED_BY = "context_doctor"
MANAGED_REASONS = {
    "tracked source file is missing",
    "tracked source file changed since ingest",
    "promoted context source is missing",
    "low-value context item from context doctor",
    "duplicate context source",
}


def context_budget_rank_hints_path(state_dir: Path | str | None = None) -> Path:
    """Return the durable path for context-budget retrieval rank hints."""

    root = Path(state_dir or get_state_dir()).expanduser().resolve()
    return root / "context_budget" / "rank_hints.json"


def context_budget_rank_hints_archive_path(state_dir: Path | str | None = None) -> Path:
    """Return the durable path for archived context-budget rank hints."""

    root = Path(state_dir or get_state_dir()).expanduser().resolve()
    return root / "context_budget" / "rank_hints_archive.json"


def normalize_source_key(source: str) -> str:
    """Normalize a source path/URI for stable hint lookup."""

    raw = str(source or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        return raw.lower()
    return str(Path(raw).expanduser().resolve(strict=False)).lower()


def _hint(
    *,
    source: str,
    action: str,
    reason: str,
    weight: float = DEFAULT_HINT_WEIGHT,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    key = normalize_source_key(source)
    if not key:
        return None
    hint_metadata = dict(metadata or {})
    hint_metadata.setdefault("managed_by", MANAGED_BY)
    return {
        "source": source,
        "source_key": key,
        "action": action,
        "weight": max(0.0, min(1.0, float(weight))),
        "reason": reason,
        "metadata": hint_metadata,
        "managed_by": MANAGED_BY,
    }


def _empty_rank_hints_payload() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "hint_count": 0, "hints": []}


def _hint_list(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    rows = payload.get("hints")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _is_managed_hint(hint: dict[str, Any]) -> bool:
    metadata = hint.get("metadata") if isinstance(hint.get("metadata"), dict) else {}
    return (
        hint.get("managed_by") == MANAGED_BY
        or metadata.get("managed_by") == MANAGED_BY
        or str(hint.get("reason") or "") in MANAGED_REASONS
    )


def _dedupe_hints(hints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for hint in hints:
        key = str(hint.get("source_key") or normalize_source_key(str(hint.get("source") or "")))
        if not key:
            continue
        normalized = dict(hint)
        normalized["source_key"] = key
        by_key[key] = normalized
    return list(by_key.values())


def build_context_budget_rank_hints(
    report: dict[str, Any],
    *,
    max_hints: int = 200,
) -> dict[str, Any]:
    """Build retrieval rank hints from a ``context doctor`` report."""

    hints_by_key: dict[str, dict[str, Any]] = {}

    def add(hint: dict[str, Any] | None) -> None:
        if not hint:
            return
        existing = hints_by_key.get(str(hint["source_key"]))
        if existing is None or (
            existing.get("action") != "exclude" and hint.get("action") == "exclude"
        ):
            hints_by_key[str(hint["source_key"])] = hint

    file_hashes = report.get("file_hashes") if isinstance(report.get("file_hashes"), dict) else {}
    for row in file_hashes.get("missing", []) or []:
        if isinstance(row, dict):
            add(
                _hint(
                    source=str(row.get("path") or ""),
                    action="exclude",
                    reason="tracked source file is missing",
                    weight=0.0,
                    metadata=row,
                )
            )
    for row in file_hashes.get("stale", []) or []:
        if isinstance(row, dict):
            add(
                _hint(
                    source=str(row.get("path") or ""),
                    action="penalize",
                    reason="tracked source file changed since ingest",
                    weight=0.5,
                    metadata=row,
                )
            )

    promoted = (
        report.get("promoted_artifacts")
        if isinstance(report.get("promoted_artifacts"), dict)
        else {}
    )
    for row in promoted.get("missing", []) or []:
        if isinstance(row, dict):
            add(
                _hint(
                    source=str(row.get("source") or ""),
                    action="exclude",
                    reason="promoted context source is missing",
                    weight=0.0,
                    metadata=row,
                )
            )

    budget = report.get("context_budget") if isinstance(report.get("context_budget"), dict) else {}
    for row in budget.get("low_value_retrieved_chunks", []) or []:
        if isinstance(row, dict):
            add(
                _hint(
                    source=str(row.get("source") or ""),
                    action="penalize",
                    reason="low-value context item from context doctor",
                    weight=0.35,
                    metadata=row,
                )
            )
    for group in budget.get("duplicate_context", []) or []:
        if not isinstance(group, dict):
            continue
        items = [item for item in group.get("items", []) or [] if isinstance(item, dict)]
        for duplicate in items[1:]:
            add(
                _hint(
                    source=str(duplicate.get("source") or ""),
                    action="penalize",
                    reason="duplicate context source",
                    weight=0.65,
                    metadata={
                        "duplicate_key": group.get("duplicate_key"),
                        "duplicate_count": group.get("count"),
                        **duplicate,
                    },
                )
            )

    hints = list(hints_by_key.values())[: max(0, int(max_hints))]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "hint_count": len(hints),
        "hints": hints,
    }


def save_context_budget_rank_hints(
    payload: dict[str, Any],
    *,
    state_dir: Path | str | None = None,
) -> Path:
    """Persist rank hints and return the written path."""

    path = context_budget_rank_hints_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, payload, sort_keys=True)
    return path


def load_context_budget_rank_hints(
    *,
    state_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Load persisted context-budget rank hints, returning an empty payload if absent."""

    path = context_budget_rank_hints_path(state_dir)
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "hint_count": 0, "hints": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema_version": SCHEMA_VERSION, "hint_count": 0, "hints": []}
    if not isinstance(payload, dict):
        return {"schema_version": SCHEMA_VERSION, "hint_count": 0, "hints": []}
    hints = payload.get("hints")
    if not isinstance(hints, list):
        payload["hints"] = []
    payload["hint_count"] = len(payload["hints"])
    return payload


def load_context_budget_rank_hint_archive(
    *,
    state_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Load archived context-budget rank hints, returning an empty archive if absent."""

    path = context_budget_rank_hints_archive_path(state_dir)
    if not path.is_file():
        payload = _empty_rank_hints_payload()
        payload["archived_count"] = 0
        return payload
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        payload = _empty_rank_hints_payload()
        payload["archived_count"] = 0
        return payload
    if not isinstance(payload, dict):
        payload = _empty_rank_hints_payload()
    payload["hints"] = _hint_list(payload)
    payload["hint_count"] = len(payload["hints"])
    payload["archived_count"] = len(payload["hints"])
    return payload


def plan_context_budget_rank_hint_cleanup(
    current_payload: dict[str, Any],
    *,
    existing_payload: dict[str, Any] | None = None,
    state_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Preview cleanup of resolved managed rank hints without writing state."""

    existing = load_context_budget_rank_hints(state_dir=state_dir)
    if existing_payload is not None:
        existing = existing_payload
    current_hints = _dedupe_hints(_hint_list(current_payload))
    existing_hints = _dedupe_hints(_hint_list(existing))
    current_keys = {str(hint.get("source_key") or "") for hint in current_hints}

    resolved: list[dict[str, Any]] = []
    preserved_unmanaged: list[dict[str, Any]] = []
    for hint in existing_hints:
        key = str(hint.get("source_key") or "")
        if key in current_keys:
            continue
        if _is_managed_hint(hint):
            resolved.append(hint)
        else:
            preserved_unmanaged.append(hint)

    cleaned_hints = _dedupe_hints([*preserved_unmanaged, *current_hints])
    rank_path = context_budget_rank_hints_path(state_dir)
    archive_path = context_budget_rank_hints_archive_path(state_dir)
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "dry_run",
        "rank_hints_path": str(rank_path),
        "archive_path": str(archive_path),
        "existing_count": len(existing_hints),
        "current_diagnostic_count": len(current_hints),
        "resolved_count": len(resolved),
        "preserved_unmanaged_count": len(preserved_unmanaged),
        "resulting_count": len(cleaned_hints),
        "resolved_hints": resolved[:50],
        "writes": [],
    }


def apply_context_budget_rank_hint_cleanup(
    current_payload: dict[str, Any],
    *,
    state_dir: Path | str | None = None,
    max_archive_hints: int = 1000,
) -> dict[str, Any]:
    """Archive resolved managed hints and write the current bounded hint set."""

    existing = load_context_budget_rank_hints(state_dir=state_dir)
    plan = plan_context_budget_rank_hint_cleanup(
        current_payload,
        existing_payload=existing,
        state_dir=state_dir,
    )
    current_hints = _dedupe_hints(_hint_list(current_payload))
    existing_hints = _dedupe_hints(_hint_list(existing))
    current_keys = {str(hint.get("source_key") or "") for hint in current_hints}
    preserved_unmanaged = [
        hint
        for hint in existing_hints
        if str(hint.get("source_key") or "") not in current_keys and not _is_managed_hint(hint)
    ]
    cleaned_hints = _dedupe_hints([*preserved_unmanaged, *current_hints])

    now = datetime.now(timezone.utc).isoformat()
    active_payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": current_payload.get("generated_at") or now,
        "cleaned_at": now,
        "hint_count": len(cleaned_hints),
        "hints": cleaned_hints,
    }
    rank_path = save_context_budget_rank_hints(active_payload, state_dir=state_dir)

    archived_hints = _hint_list(load_context_budget_rank_hint_archive(state_dir=state_dir))
    newly_resolved = _hint_list({"hints": plan.get("resolved_hints", [])})
    for hint in newly_resolved:
        archived = dict(hint)
        archived["archived_at"] = now
        archived["archive_reason"] = "resolved_context_doctor_signal"
        archived_hints.append(archived)
    archive_limit = max(0, int(max_archive_hints))
    archived_hints = _dedupe_hints(archived_hints)
    archived_hints = archived_hints[-archive_limit:] if archive_limit else []
    archive_payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now,
        "archived_count": len(archived_hints),
        "hint_count": len(archived_hints),
        "hints": archived_hints,
    }
    archive_path = context_budget_rank_hints_archive_path(state_dir)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(archive_path, archive_payload, sort_keys=True)

    result = dict(plan)
    result.update(
        {
            "mode": "applied",
            "rank_hints_path": str(rank_path),
            "archive_path": str(archive_path),
            "writes": [str(rank_path), str(archive_path)],
        }
    )
    return result


def rank_hint_for_source(
    source: str,
    hints_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return the matching rank hint for a source, if one exists."""

    key = normalize_source_key(source)
    if not key:
        return None
    payload = hints_payload if hints_payload is not None else load_context_budget_rank_hints()
    for hint in payload.get("hints", []) or []:
        if not isinstance(hint, dict):
            continue
        if str(hint.get("source_key") or "") == key:
            return hint
    return None
