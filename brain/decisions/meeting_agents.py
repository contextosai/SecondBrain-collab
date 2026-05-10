"""Role-based multi-agent pipeline for meeting-to-decisions workflows."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from .meeting import (
    MeetingActionItem,
    MeetingDecision,
    MeetingExtraction,
    MeetingNotesExtractor,
    MeetingQuestion,
    group_actions_by_owner,
)


@dataclass(frozen=True)
class AgentReport:
    agent_id: str
    decision_key: str
    summary: str
    confidence: float
    notes: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgenticMeetingResult:
    extraction: MeetingExtraction
    actions_by_owner: dict[str, list[MeetingActionItem]]
    reports: list[AgentReport]


class ExtractorAgent:
    agent_id = "extractor"
    decision_key = "myra.meeting.extractor"

    def __init__(self) -> None:
        self._extractor = MeetingNotesExtractor()

    def run(self, *, transcript_text: str) -> tuple[MeetingExtraction, AgentReport]:
        extraction = self._extractor.extract(transcript_text)
        count = len(extraction.decisions) + len(extraction.actions) + len(extraction.questions)
        confidence = 0.9 if count > 0 else 0.55
        extraction.actions = [
            replace(
                action,
                extraction_mode="local_agents",
                extraction_confidence=confidence,
                evidence_text=action.evidence_text or action.text,
            )
            for action in extraction.actions
        ]
        report = AgentReport(
            agent_id=self.agent_id,
            decision_key=self.decision_key,
            summary=(
                f"Parsed {len(extraction.decisions)} decisions, "
                f"{len(extraction.actions)} actions, {len(extraction.questions)} questions."
            ),
            confidence=confidence,
            metadata={
                "decision_count": len(extraction.decisions),
                "action_count": len(extraction.actions),
                "question_count": len(extraction.questions),
            },
        )
        return extraction, report


class VerifierAgent:
    agent_id = "verifier"
    decision_key = "myra.meeting.verifier"

    def run(self, *, extraction: MeetingExtraction) -> tuple[MeetingExtraction, AgentReport]:
        decisions = _dedupe_decisions(extraction.decisions)
        actions = _dedupe_actions(extraction.actions)
        questions = _dedupe_questions(extraction.questions)

        notes: list[str] = []
        dropped_decisions = len(extraction.decisions) - len(decisions)
        dropped_actions = len(extraction.actions) - len(actions)
        dropped_questions = len(extraction.questions) - len(questions)
        if dropped_decisions:
            notes.append(f"dropped_duplicate_decisions={dropped_decisions}")
        if dropped_actions:
            notes.append(f"dropped_duplicate_actions={dropped_actions}")
        if dropped_questions:
            notes.append(f"dropped_duplicate_questions={dropped_questions}")

        missing_owner = sum(1 for action in actions if not action.owner)
        missing_due = sum(1 for action in actions if not action.due_date)
        if missing_owner:
            notes.append(f"actions_missing_owner={missing_owner}")
        if missing_due:
            notes.append(f"actions_missing_due={missing_due}")

        filtered = MeetingExtraction(decisions=decisions, actions=actions, questions=questions)
        confidence = 0.88 if not missing_owner else 0.75
        filtered.actions = [
            replace(
                action,
                extraction_mode="local_agents",
                extraction_confidence=confidence,
                evidence_text=action.evidence_text or action.text,
            )
            for action in filtered.actions
        ]
        report = AgentReport(
            agent_id=self.agent_id,
            decision_key=self.decision_key,
            summary=(
                f"Verified extraction quality (owners missing={missing_owner}, "
                f"due dates missing={missing_due})."
            ),
            confidence=confidence,
            notes=tuple(notes),
            metadata={
                "missing_owner_count": missing_owner,
                "missing_due_count": missing_due,
            },
        )
        return filtered, report


class PlannerAgent:
    agent_id = "planner"
    decision_key = "myra.meeting.planner"

    def run(self, *, extraction: MeetingExtraction) -> tuple[list[MeetingActionItem], AgentReport]:
        now_iso = datetime.now(timezone.utc).isoformat()
        planned_actions: list[MeetingActionItem] = []
        critical = 0
        for action in extraction.actions:
            normalized = action
            if (action.priority == "critical") or ("urgent" in action.text.lower()):
                critical += 1
            planned_actions.append(normalized)

        report = AgentReport(
            agent_id=self.agent_id,
            decision_key=self.decision_key,
            summary=f"Prepared execution plan for {len(planned_actions)} follow-up actions.",
            confidence=0.84 if planned_actions else 0.72,
            notes=(f"planned_at={now_iso}",),
            metadata={
                "task_count": len(planned_actions),
                "critical_task_count": critical,
            },
        )
        return planned_actions, report


class NotifierAgent:
    agent_id = "notifier"
    decision_key = "myra.meeting.notifier"

    def run(
        self, *, actions: list[MeetingActionItem]
    ) -> tuple[dict[str, list[MeetingActionItem]], AgentReport]:
        grouped = group_actions_by_owner(actions)
        owner_scoped = {owner: items for owner, items in grouped.items() if owner != "unassigned"}
        unassigned_count = len(grouped.get("unassigned", []))
        report = AgentReport(
            agent_id=self.agent_id,
            decision_key=self.decision_key,
            summary=f"Prepared owner notifications for {len(owner_scoped)} owners.",
            confidence=0.9 if owner_scoped else 0.7,
            notes=(f"unassigned_actions={unassigned_count}",),
            metadata={
                "owner_count": len(owner_scoped),
                "unassigned_count": unassigned_count,
            },
        )
        return owner_scoped, report


class MeetingAgentOrchestrator:
    """Execute role-based meeting processing with explicit agent boundaries."""

    def __init__(self) -> None:
        self._extractor = ExtractorAgent()
        self._verifier = VerifierAgent()
        self._planner = PlannerAgent()
        self._notifier = NotifierAgent()

    def run(self, *, transcript_text: str) -> AgenticMeetingResult:
        extraction, extractor_report = self._extractor.run(transcript_text=transcript_text)
        verified, verifier_report = self._verifier.run(extraction=extraction)
        planned_actions, planner_report = self._planner.run(extraction=verified)
        actions_by_owner, notifier_report = self._notifier.run(actions=planned_actions)

        # Keep verified extraction but swap in planner-normalized actions.
        final_extraction = MeetingExtraction(
            decisions=verified.decisions,
            actions=planned_actions,
            questions=verified.questions,
        )
        return AgenticMeetingResult(
            extraction=final_extraction,
            actions_by_owner=actions_by_owner,
            reports=[extractor_report, verifier_report, planner_report, notifier_report],
        )


def _dedupe_decisions(items: list[MeetingDecision]) -> list[MeetingDecision]:
    seen: set[str] = set()
    out: list[MeetingDecision] = []
    for item in items:
        key = item.text.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _dedupe_actions(items: list[MeetingActionItem]) -> list[MeetingActionItem]:
    seen: set[str] = set()
    out: list[MeetingActionItem] = []
    for item in items:
        key = f"{item.owner or ''}:{item.text.strip().lower()}:{item.due_date or ''}"
        if not key.strip(":") or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _dedupe_questions(items: list[MeetingQuestion]) -> list[MeetingQuestion]:
    seen: set[str] = set()
    out: list[MeetingQuestion] = []
    for item in items:
        key = item.text.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
