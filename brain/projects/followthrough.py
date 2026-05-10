"""Shared follow-through helpers for commitment reminders."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


def _today() -> date:
    return datetime.now(timezone.utc).date()


def latest_commitment_action(*, settings: Any, commitment_id: str) -> dict[str, Any] | None:
    from brain.actions import GovernedActionStore

    rows = GovernedActionStore(settings.paths.db_path).list_actions(limit=200)
    linked = [
        row
        for row in rows
        if str((row.get("metadata") or {}).get("commitment_id") or row.get("source_ref") or "")
        == commitment_id
    ]
    return linked[0] if linked else None


def queue_commitment_reminder(*, settings: Any, commitment_id: str) -> Any:
    from brain.actions import GovernedActionStore
    from brain.projects.store import ProjectStore

    store = ProjectStore(settings.paths.db_path)
    commitment = store.get_commitment(commitment_id)
    if commitment is None:
        raise ValueError(f"Commitment not found: {commitment_id}")
    if not commitment.owner:
        raise ValueError("Commitment has no owner, so no reminder target is available.")

    latest = latest_commitment_action(settings=settings, commitment_id=commitment_id)
    if latest and (
        str(latest.get("status") or "") == "pending_approval"
        or str(latest.get("approval_status") or "") == "pending"
    ):
        raise ValueError(
            f"Commitment {commitment_id} already has a pending governed action: "
            f"{latest.get('action_id')}"
        )

    action_store = GovernedActionStore(settings.paths.db_path)
    action = action_store.create_action(
        action_type="commitment_reminder",
        title=f"Send reminder for commitment '{commitment.title}'",
        target=commitment.owner,
        status="pending_approval",
        requires_approval=True,
        approval_gate="human_review",
        approval_status="pending",
        policy_level=settings.proactivity.level,
        trace_id=f"commitment:{commitment_id}",
        source_type="commitment_reminder",
        source_ref=commitment_id,
        metadata={
            "commitment_id": commitment.commitment_id,
            "commitment_title": commitment.title,
            "owner": commitment.owner,
            "owner_person_id": commitment.owner_person_id or "",
            "due_date": commitment.due_date or "",
            "project_id": commitment.project_id or "",
            "origin_type": commitment.origin_type or "",
            "origin_ref": commitment.origin_ref or "",
            "notes": commitment.notes,
            "from_agent": "commitments",
            "to_agent": commitment.owner,
            "task": "commitment.reminder",
            "payload": {
                "commitment_id": commitment.commitment_id,
                "title": commitment.title,
                "owner": commitment.owner,
                "owner_person_id": commitment.owner_person_id or "",
                "due_date": commitment.due_date or "",
                "project_id": commitment.project_id or "",
                "origin_type": commitment.origin_type or "",
                "origin_ref": commitment.origin_ref or "",
                "notes": commitment.notes,
            },
            "correlation_id": f"commitment:{commitment.commitment_id}",
        },
    )
    store.update_commitment(
        commitment.commitment_id,
        metadata_patch={
            "reminder_state": "pending",
            "last_governed_action_id": action.action_id,
            "last_governed_action_type": action.action_type,
            "last_governed_action_status": action.status,
        },
    )
    return action


def conversation_commitments_ready_for_reminder(
    *,
    settings: Any,
    days_ahead: int,
    limit: int,
) -> list[dict[str, Any]]:
    return commitments_ready_for_reminder(
        settings=settings,
        origin_type="conversation",
        days_ahead=days_ahead,
        limit=limit,
    )


def meeting_commitments_ready_for_reminder(
    *,
    settings: Any,
    days_ahead: int,
    limit: int,
) -> list[dict[str, Any]]:
    return commitments_ready_for_reminder(
        settings=settings,
        origin_type="meeting",
        days_ahead=days_ahead,
        limit=limit,
    )


def commitments_ready_for_reminder(
    *,
    settings: Any,
    origin_type: str,
    days_ahead: int,
    limit: int,
) -> list[dict[str, Any]]:
    from brain.projects.store import ProjectStore

    today = _today()
    store = ProjectStore(settings.paths.db_path)
    rows = [
        row
        for row in store.list_commitments(origin_type=origin_type)
        if str(row.get("status") or "") in {"open", "in_progress"}
    ]
    candidates: list[dict[str, Any]] = []
    for row in rows:
        commitment_id = str(row.get("commitment_id") or "")
        owner = str(row.get("owner") or "").strip()
        if not commitment_id or not owner:
            continue
        metadata = row.get("metadata") or {}
        if str(metadata.get("reminder_state") or "") in {"pending", "sent", "denied"}:
            continue
        due_date = _parse_date(str(row.get("due_date") or ""))
        if due_date is None:
            continue
        days_until = (due_date - today).days
        if days_until > days_ahead:
            continue
        latest = latest_commitment_action(settings=settings, commitment_id=commitment_id)
        if latest and (
            str(latest.get("status") or "") == "pending_approval"
            or str(latest.get("approval_status") or "") == "pending"
        ):
            continue
        if origin_type == "conversation":
            if days_until < 0:
                why = f"promoted email promise is overdue by {abs(days_until)} day(s)"
            elif days_until == 0:
                why = "promoted email promise is due today"
            else:
                why = f"promoted email promise is due in {days_until} day(s)"
        else:
            extraction_mode = str(metadata.get("extraction_mode") or "meeting").strip()
            confidence = metadata.get("extraction_confidence")
            confidence_suffix = (
                f" [{extraction_mode} conf={float(confidence):.2f}]"
                if isinstance(confidence, (int, float))
                else f" [{extraction_mode}]"
            )
            if days_until < 0:
                why = (
                    f"meeting commitment is overdue by {abs(days_until)} day(s){confidence_suffix}"
                )
            elif days_until == 0:
                why = f"meeting commitment is due today{confidence_suffix}"
            else:
                why = f"meeting commitment is due in {days_until} day(s){confidence_suffix}"
        candidates.append(
            {
                "commitment_id": commitment_id,
                "title": str(row.get("title") or commitment_id),
                "owner": owner,
                "owner_person_id": str(row.get("owner_person_id") or "") or None,
                "due_date": str(row.get("due_date") or ""),
                "project_id": str(row.get("project_id") or "") or None,
                "origin_type": origin_type,
                "metadata": metadata,
                "why": why,
            }
        )
    candidates.sort(
        key=lambda row: (_parse_date(row.get("due_date")) or date.max, str(row.get("title") or ""))
    )
    return candidates[:limit]
