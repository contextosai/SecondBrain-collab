"""Nididhyasan: convert reflected knowledge into practice loops."""

from __future__ import annotations

from typing import Any

from .schemas import ImplementationType, MananRecord, NididhyasanRecord


def build_nididhyasan_record(
    manan: MananRecord,
    *,
    implementation_type: ImplementationType | str = ImplementationType.PRINCIPLE,
    title: str | None = None,
    owner: str = "user",
    frequency: str = "weekly",
    review_prompt: str | None = None,
    success_metric: str | None = None,
    status: str = "planned",
) -> NididhyasanRecord:
    kind = (
        implementation_type
        if isinstance(implementation_type, ImplementationType)
        else ImplementationType(str(implementation_type))
    )
    action_title = title or (
        manan.principles[0] if manan.principles else f"Apply reflected knowledge {manan.manan_id}"
    )
    action: dict[str, Any] = {
        "title": action_title,
        "description": manan.resolved_understanding,
        "owner": owner,
        "status": status,
    }
    practice_loop = {
        "frequency": frequency,
        "review_prompt": review_prompt
        or "Which reflected ideas became real behavior, design, or execution?",
        "success_metric": success_metric
        or "At least one observable habit, decision, checklist, task, or project artifact changes.",
    }
    memory_upgrade = {
        "eligible_for_long_term_memory": True,
        "reason": "The knowledge has been reflected on and converted into an explicit practice loop.",  # noqa: E501
    }
    return NididhyasanRecord(
        linked_manan_id=manan.manan_id,
        implementation_type=kind,
        action=action,
        practice_loop=practice_loop,
        memory_upgrade=memory_upgrade,
    )


def implementation_sections(record: NididhyasanRecord) -> dict[str, object]:
    return {
        "what_should_change": record.action.get("description") or record.action.get("title"),
        "implementation_type": record.implementation_type.value,
        "how_it_will_be_practiced": record.practice_loop,
        "success_metric": record.practice_loop.get("success_metric"),
        "review_cadence": record.practice_loop.get("frequency"),
    }


__all__ = ["build_nididhyasan_record", "implementation_sections"]
