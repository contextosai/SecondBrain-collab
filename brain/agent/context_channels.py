"""Structured context channels for long-running agentic runs.

The channel bundle keeps compact working memory, credibility review, and a
consolidated timeline instead of carrying unbounded history.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Iterable, Literal

from brain.tasks.model import (
    AgentContextChannels,
    AgentContextJournalEntry,
    AgentContextReviewFinding,
    AgentContextTimelineEvent,
    Critique,
    Plan,
    PlanStep,
    StepArtifact,
)

CREDIBLE_TIMELINE_THRESHOLD = 0.70
CredibilityLabel = Literal[
    "trustworthy",
    "highly_plausible",
    "plausible",
    "speculative",
    "misguided",
]


def credibility_label(score: float) -> CredibilityLabel:
    """Return the review label for a normalized credibility score."""

    score = _clamp_score(score)
    if score >= 0.90:
        return "trustworthy"
    if score >= 0.70:
        return "highly_plausible"
    if score >= 0.50:
        return "plausible"
    if score >= 0.30:
        return "speculative"
    return "misguided"


def build_initial_agentic_context_channels(goal: str, plan: Plan) -> AgentContextChannels:
    """Create the journal channel once planning has produced the first plan."""

    channels = AgentContextChannels()
    channels.journal.append(
        AgentContextJournalEntry(
            entry_type="decision",
            text=(
                f"Planned {len(plan.steps)} step{'s' if len(plan.steps) != 1 else ''} "
                f"for goal: {_compact_text(goal, 180)}"
            ),
            priority="high",
            phase="planning",
            round_number=0,
            refs=[plan.plan_id],
        )
    )
    if plan.stop_conditions:
        channels.journal.append(
            AgentContextJournalEntry(
                entry_type="observation",
                text="Stop conditions: "
                + "; ".join(_compact_text(s, 120) for s in plan.stop_conditions),
                priority="medium",
                phase="planning",
                round_number=0,
                refs=[plan.plan_id],
            )
        )
    channels.updated_at = _now_iso()
    return channels


def advance_agentic_context_channels(
    previous: AgentContextChannels,
    *,
    goal: str,
    plan: Plan,
    artifacts: list[StepArtifact],
    critique: Critique,
    iteration: int,
) -> AgentContextChannels:
    """Fold one execution/critique round into the structured channel bundle."""

    channels = previous.model_copy(deep=True)
    steps_by_id = {step.step_id: step for step in plan.steps}
    new_findings: list[AgentContextReviewFinding] = []

    for artifact in artifacts:
        step = steps_by_id.get(artifact.step_id)
        channels.journal.append(_journal_entry_for_artifact(artifact, step, iteration))
        finding = _review_finding_for_artifact(artifact, step, critique)
        channels.review.append(finding)
        new_findings.append(finding)

    for failure in critique.failures:
        channels.journal.append(
            AgentContextJournalEntry(
                entry_type="question",
                text=f"Critic flagged unresolved work: {_compact_text(failure, 220)}",
                priority="high",
                phase="critique",
                round_number=iteration,
                refs=[plan.plan_id],
            )
        )

    for issue in critique.constitutional_issues:
        channels.journal.append(
            AgentContextJournalEntry(
                entry_type="question",
                text=f"Constitutional review issue: {_compact_text(issue, 220)}",
                priority="critical",
                phase="critique",
                round_number=iteration,
                refs=[plan.plan_id],
            )
        )

    channels.journal.append(
        AgentContextJournalEntry(
            entry_type="decision",
            text=(
                f"Critic {'accepted' if critique.passed else 'rejected'} "
                f"iteration {iteration} for goal: {_compact_text(goal, 140)}"
            ),
            priority="high" if critique.passed else "critical",
            phase="critique",
            round_number=iteration,
            refs=[plan.plan_id],
        )
    )

    channels.timeline = _merge_timeline(channels.timeline, new_findings, iteration)
    channels.timeline_confidence = _timeline_confidence(channels.timeline)
    channels.timeline_summary = _timeline_summary(channels.timeline)
    channels.gaps = _top_gaps(artifacts, critique)
    channels.updated_at = _now_iso()
    return channels


def render_context_channels(
    channels: AgentContextChannels,
    *,
    max_journal_entries: int = 8,
    max_review_findings: int = 8,
    max_timeline_events: int = 10,
) -> str:
    """Render a compact prompt block from channel state."""

    parts: list[str] = []
    if channels.journal:
        parts.append("Director journal:")
        for entry in channels.journal[-max_journal_entries:]:
            parts.append(
                f"- [{entry.priority}/{entry.entry_type}/round {entry.round_number}] {entry.text}"
            )

    credible_findings = [
        finding for finding in channels.review if finding.credibility >= CREDIBLE_TIMELINE_THRESHOLD
    ]
    if credible_findings:
        parts.append("Critic review:")
        for finding in credible_findings[-max_review_findings:]:
            parts.append(f"- [{finding.credibility:.2f} {finding.label}] {finding.text}")

    if channels.timeline:
        parts.append(f"Critic timeline (confidence {channels.timeline_confidence:.2f}):")
        for event in channels.timeline[-max_timeline_events:]:
            parts.append(f"- [round {event.round_number}] {event.text}")

    if channels.gaps:
        parts.append("Open gaps:")
        parts.extend(f"- {gap}" for gap in channels.gaps[:3])

    return "\n".join(parts)


def _journal_entry_for_artifact(
    artifact: StepArtifact,
    step: PlanStep | None,
    iteration: int,
) -> AgentContextJournalEntry:
    step_text = step.description if step is not None else artifact.step_id
    if artifact.ok:
        text = (
            f"Step {artifact.step_id} completed: {_compact_text(step_text, 100)}. "
            f"Observed {_artifact_summary(artifact, 180)}"
        )
        return AgentContextJournalEntry(
            entry_type="finding",
            text=text,
            priority="medium",
            phase="execution",
            round_number=iteration,
            refs=[artifact.step_id],
        )
    return AgentContextJournalEntry(
        entry_type="observation",
        text=f"Step {artifact.step_id} failed or blocked: {_compact_text(artifact.error or '', 220)}",  # noqa: E501
        priority="high",
        phase="execution",
        round_number=iteration,
        refs=[artifact.step_id],
    )


def _review_finding_for_artifact(
    artifact: StepArtifact,
    step: PlanStep | None,
    critique: Critique,
) -> AgentContextReviewFinding:
    score = _artifact_credibility(artifact, step, critique)
    contradictions = [
        failure for failure in critique.failures if artifact.step_id.lower() in failure.lower()
    ]
    if artifact.ok:
        text = f"{artifact.step_id}: {_artifact_summary(artifact, 240)}"
        rationale = "successful step output"
    else:
        text = f"{artifact.step_id}: {artifact.error or 'step did not produce a supported result'}"
        rationale = "failed or blocked step"

    if step is not None and step.success_criteria:
        rationale += f"; success criteria: {_compact_text(step.success_criteria, 100)}"

    return AgentContextReviewFinding(
        text=_compact_text(text, 280),
        credibility=score,
        label=credibility_label(score),
        evidence_refs=[artifact.step_id],
        source_step_ids=[artifact.step_id],
        contradictions=contradictions,
        rationale=rationale,
    )


def _artifact_credibility(
    artifact: StepArtifact,
    step: PlanStep | None,
    critique: Critique,
) -> float:
    if not artifact.ok:
        return 0.18

    score = 0.74
    if artifact.tool_result:
        score += 0.08
    if artifact.text_output:
        score += 0.04
    if step is not None and step.success_criteria:
        score += 0.04
    if any(artifact.step_id.lower() in failure.lower() for failure in critique.failures):
        score -= 0.35
    if critique.constitutional_issues:
        score -= 0.10
    return _clamp_score(score)


def _merge_timeline(
    existing: list[AgentContextTimelineEvent],
    findings: Iterable[AgentContextReviewFinding],
    iteration: int,
) -> list[AgentContextTimelineEvent]:
    by_key: dict[str, AgentContextTimelineEvent] = {
        _dedupe_key(event.text): event.model_copy(deep=True) for event in existing
    }
    for finding in findings:
        if finding.credibility < CREDIBLE_TIMELINE_THRESHOLD:
            continue
        key = _dedupe_key(finding.text)
        current = by_key.get(key)
        if current is None or finding.credibility > current.credibility:
            by_key[key] = AgentContextTimelineEvent(
                text=finding.text,
                round_number=iteration,
                credibility=finding.credibility,
                evidence_refs=list(finding.evidence_refs),
                source_finding_ids=[finding.finding_id],
            )
            continue
        current.source_finding_ids = _dedupe_strings(
            [*current.source_finding_ids, finding.finding_id]
        )
        current.evidence_refs = _dedupe_strings([*current.evidence_refs, *finding.evidence_refs])

    return sorted(by_key.values(), key=lambda event: (event.round_number, event.text))


def _timeline_confidence(events: list[AgentContextTimelineEvent]) -> float:
    if not events:
        return 0.0
    return round(sum(event.credibility for event in events) / len(events), 3)


def _timeline_summary(events: list[AgentContextTimelineEvent]) -> str:
    if not events:
        return ""
    texts = [event.text for event in events[-3:]]
    return _compact_text(" | ".join(texts), 500)


def _top_gaps(artifacts: list[StepArtifact], critique: Critique) -> list[str]:
    gaps: list[str] = []
    gaps.extend(_compact_text(failure, 180) for failure in critique.failures)
    gaps.extend(_compact_text(issue, 180) for issue in critique.constitutional_issues)
    for artifact in artifacts:
        if not artifact.ok and artifact.error:
            gaps.append(f"{artifact.step_id}: {artifact.error}")
    return _dedupe_strings(gaps)[:3]


def _artifact_summary(artifact: StepArtifact, limit: int) -> str:
    if artifact.text_output:
        return _compact_text(artifact.text_output, limit)
    if artifact.tool_result is not None:
        return _compact_text(str(artifact.tool_result), limit)
    return "no textual output"


def _compact_text(text: str, limit: int) -> str:
    normalized = " ".join(str(text or "").split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 1)].rstrip() + "..."


def _dedupe_key(text: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return " ".join(normalized.split())


def _dedupe_strings(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _clamp_score(score: float) -> float:
    return round(min(1.0, max(0.0, float(score))), 3)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
