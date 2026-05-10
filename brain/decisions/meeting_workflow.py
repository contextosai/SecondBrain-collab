"""Reusable meeting-to-decisions workflow service."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Literal
from typing import Any

from brain.decisions import DecisionCatalog, RuntimeDecisionRecord, RuntimeDecisionStore
from brain.decisions.meeting_adk import ADKMeetingAgentOrchestrator, adk_runtime_available
from brain.decisions.meeting_agents import MeetingAgentOrchestrator
from brain.decisions.meeting import (
    render_catalog_markdown,
    render_followups_markdown,
    render_owner_pings_markdown,
)
from brain.actions import GovernedActionStore
from brain.graph import PeopleGraphService
from brain.proactivity import ProactivityLevel, can_auto_send
from brain.prompts import PromptStore
from brain.projects.store import ProjectStore
from brain.workflows.scheduler import Scheduler


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class MeetingWorkflowRequest:
    transcript_file: Path
    project: str | None = None
    project_id: str | None = None
    meeting_title: str | None = None
    meeting_date: str | None = None
    prompts_dir: Path | None = None
    engine: Literal["auto", "local", "adk"] = "auto"
    adk_model: str = "gemini-2.5-flash"
    ping_owners: bool = True
    publish_a2a_pings: bool = False
    proactivity_level: Literal["observer", "advisor", "assistant", "partner"] = "advisor"
    from_agent: str = "meeting_decisions"


@dataclass(frozen=True)
class MeetingWorkflowStep:
    step_id: str
    label: str
    status: str
    detail: str = ""


@dataclass
class MeetingWorkflowResult:
    meeting_title: str
    meeting_date: str
    transcript_file: Path
    decision_artifact: Path
    followups_artifact: Path
    ping_artifact: Path | None
    decisions_count: int
    actions_count: int
    questions_count: int
    catalog_rows_count: int
    task_count: int
    ping_owner_count: int
    a2a_ping_count: int
    runtime_record_id: str
    created_tasks: list[dict[str, Any]] = field(default_factory=list)
    created_commitments: list[dict[str, Any]] = field(default_factory=list)
    governed_actions: list[dict[str, Any]] = field(default_factory=list)
    step_results: list[MeetingWorkflowStep] = field(default_factory=list)


def is_valid_meeting_date(value: str | None) -> bool:
    if value is None:
        return True
    return _DATE_RE.match(value) is not None


def _report_confidence_map(agentic: Any) -> dict[str, float]:
    report_map: dict[str, float] = {}
    for report in getattr(agentic, "reports", []):
        try:
            report_map[str(report.agent_id)] = float(report.confidence)
        except Exception:
            continue
    return report_map


def _meeting_extraction_mode(*, selected_engine: str, action: Any) -> str:
    mode = str(getattr(action, "extraction_mode", "") or "").strip()
    if mode:
        return mode
    if selected_engine == "adk":
        return "adk"
    return "local_agents"


def _meeting_extraction_confidence(*, agentic: Any, action: Any) -> float | None:
    try:
        action_confidence = getattr(action, "extraction_confidence", None)
        if action_confidence is not None:
            return float(action_confidence)
    except Exception:
        pass
    report_map = _report_confidence_map(agentic)
    for key in ("verifier", "extractor", "planner"):
        if key in report_map:
            return report_map[key]
    return None


def run_meeting_workflow(
    *,
    request: MeetingWorkflowRequest,
    vault_path: Path,
    db_path: Path,
    event_log: Any,
    decision_catalog: DecisionCatalog,
    runtime_store: RuntimeDecisionStore,
    a2a_bus: Any | None = None,
) -> MeetingWorkflowResult:
    steps: list[MeetingWorkflowStep] = []

    transcript_file = request.transcript_file
    if not transcript_file.exists():
        raise FileNotFoundError(f"Transcript not found: {transcript_file}")
    if not is_valid_meeting_date(request.meeting_date):
        raise ValueError("Invalid meeting date format. Use YYYY-MM-DD.")
    if request.engine not in {"auto", "local", "adk"}:
        raise ValueError("Invalid engine. Use auto, local, or adk.")

    source_text = transcript_file.read_text(encoding="utf-8")
    steps.append(
        MeetingWorkflowStep(
            step_id="load_transcript",
            label="Load transcript",
            status="completed",
            detail=f"{transcript_file}",
        )
    )

    prompt_overrides_dir = request.prompts_dir or (vault_path / "_prompts")
    prompt_store = PromptStore(overrides_dir=prompt_overrides_dir)
    prompt_store_dir = prompt_store.overrides_dir
    if prompt_store_dir is not None and prompt_store_dir.exists():
        prompt_detail = f"overrides enabled ({prompt_store_dir})"
    elif prompt_store_dir is not None:
        prompt_detail = f"defaults only (override dir missing: {prompt_store_dir})"
    else:
        prompt_detail = "defaults only"
    steps.append(
        MeetingWorkflowStep(
            step_id="load_prompt_store",
            label="Load prompt store",
            status="completed",
            detail=prompt_detail,
        )
    )

    selected_engine = "local"
    if request.engine == "local":
        agentic = MeetingAgentOrchestrator().run(transcript_text=source_text)
    elif request.engine == "adk":
        available, reason = adk_runtime_available()
        if not available:
            raise ValueError(reason or "ADK runtime unavailable.")
        agentic = ADKMeetingAgentOrchestrator(
            model=request.adk_model,
            prompt_store=prompt_store,
        ).run(transcript_text=source_text)
        if _is_empty_extraction(agentic):
            raise ValueError("ADK run returned empty extraction output.")
        selected_engine = "adk"
    else:
        available, reason = adk_runtime_available()
        if available:
            try:
                agentic = ADKMeetingAgentOrchestrator(
                    model=request.adk_model,
                    prompt_store=prompt_store,
                ).run(transcript_text=source_text)
                if _is_empty_extraction(agentic):
                    raise ValueError("ADK run returned empty extraction output.")
                selected_engine = "adk"
            except Exception as exc:  # pragma: no cover - network/model runtime path
                agentic = MeetingAgentOrchestrator().run(transcript_text=source_text)
                selected_engine = "local"
                steps.append(
                    MeetingWorkflowStep(
                        step_id="adk_fallback",
                        label="ADK fallback",
                        status="skipped",
                        detail=f"ADK run failed, using local agents: {exc}",
                    )
                )
        else:
            agentic = MeetingAgentOrchestrator().run(transcript_text=source_text)
            selected_engine = "local"
            if reason:
                steps.append(
                    MeetingWorkflowStep(
                        step_id="adk_fallback",
                        label="ADK fallback",
                        status="skipped",
                        detail=f"ADK unavailable, using local agents: {reason}",
                    )
                )

    steps.append(
        MeetingWorkflowStep(
            step_id="select_engine",
            label="Select orchestration engine",
            status="completed",
            detail=selected_engine,
        )
    )

    extracted = agentic.extraction

    for report in agentic.reports:
        runtime_store.emit(
            RuntimeDecisionRecord(
                decision_key=report.decision_key,
                decision_version="1.0.0",
                output={"selected": report.metadata},
                confidence=report.confidence,
                rationale={
                    "reason_codes": [f"AGENT_{report.agent_id.upper()}"],
                    "top_factors": list(report.notes),
                },
                evidence_refs=[str(transcript_file)],
                metadata={"agent_id": report.agent_id, "summary": report.summary},
            ),
            event_log=event_log,
        )
        steps.append(
            MeetingWorkflowStep(
                step_id=f"agent_{report.agent_id}",
                label=f"{report.agent_id.title()} agent",
                status="completed",
                detail=report.summary,
            )
        )

    resolved_title = (
        request.meeting_title or transcript_file.stem.replace("_", " ").replace("-", " ").title()
    )
    resolved_date = request.meeting_date or datetime.now().strftime("%Y-%m-%d")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = _safe_slug(f"{resolved_title}_{resolved_date}")

    decisions_dir = vault_path / "03_decisions"
    inbox_dir = vault_path / "00_inbox"
    decisions_dir.mkdir(parents=True, exist_ok=True)
    inbox_dir.mkdir(parents=True, exist_ok=True)

    decision_artifact = decisions_dir / f"meeting_{slug}_{stamp}.md"
    decision_artifact.write_text(
        render_catalog_markdown(
            meeting_title=resolved_title,
            meeting_date=resolved_date,
            source_path=str(transcript_file),
            decisions=extracted.decisions,
        ),
        encoding="utf-8",
    )
    catalog_rows = decision_catalog.extract_from_markdown(
        decision_artifact, project=request.project
    )
    steps.append(
        MeetingWorkflowStep(
            step_id="write_decisions",
            label="Write decision artifact + sync catalog",
            status="completed",
            detail=f"artifact={decision_artifact.name}, rows={len(catalog_rows)}",
        )
    )

    project_store = ProjectStore(db_path)
    action_store = GovernedActionStore(db_path)
    people_graph = PeopleGraphService(db_path)
    scheduler = Scheduler(db_path)
    task_ids_by_line: dict[int, str] = {}
    created_tasks: list[dict[str, Any]] = []
    created_commitments: list[dict[str, Any]] = []
    report_confidences = _report_confidence_map(agentic)
    owner_links = people_graph.sync_meeting_actions(
        meeting_title=resolved_title,
        meeting_date=resolved_date,
        source_ref=str(transcript_file),
        actions=[
            {
                "text": action.text,
                "owner": action.owner or "",
                "due_date": action.due_date or "",
                "source_line": action.source_line,
            }
            for action in extracted.actions
        ],
        participants=[],
    )
    resolved_actions = []
    for action in extracted.actions:
        due = action.due_date
        if due and due.startswith("+"):
            due = scheduler.parse_relative_date(due)
        owner_link = next(
            (row for row in owner_links if row["owner"] == (action.owner or "")),
            {
                "owner_person_id": None,
                "owner_resolution_confidence": None,
                "unresolved_owner": bool(action.owner),
            },
        )
        resolved_action = replace(
            action,
            owner_person_id=owner_link.get("owner_person_id"),
            owner_resolution_confidence=owner_link.get("owner_resolution_confidence"),
            unresolved_owner=bool(owner_link.get("unresolved_owner")),
        )
        description = (
            f"Meeting: {resolved_title} ({resolved_date})\n"
            f"Source: {transcript_file}\n"
            f"Owner: {resolved_action.owner or 'unassigned'}"
        )
        task = project_store.create_task(
            title=resolved_action.text,
            description=description,
            priority=resolved_action.priority,
            due_date=due,
            project_id=request.project_id,
            owner=resolved_action.owner or "",
            owner_person_id=resolved_action.owner_person_id,
        )
        if resolved_action.source_line is not None:
            task_ids_by_line[resolved_action.source_line] = task.task_id
        created_tasks.append(
            {
                "task_id": task.task_id,
                "title": task.title,
                "owner": resolved_action.owner or "",
                "owner_person_id": resolved_action.owner_person_id or "",
                "due_date": task.due_date or "",
                "unresolved_owner": "true" if resolved_action.unresolved_owner else "false",
            }
        )
        extraction_mode = _meeting_extraction_mode(
            selected_engine=selected_engine,
            action=resolved_action,
        )
        extraction_confidence = _meeting_extraction_confidence(
            agentic=agentic,
            action=resolved_action,
        )
        commitment = project_store.create_commitment(
            title=resolved_action.text,
            task_id=task.task_id,
            priority=resolved_action.priority,
            due_date=task.due_date,
            project_id=request.project_id,
            owner=resolved_action.owner or "",
            owner_person_id=resolved_action.owner_person_id,
            origin_type="meeting",
            origin_ref=str(transcript_file),
            notes=description,
            metadata={
                "meeting_title": resolved_title,
                "meeting_date": resolved_date,
                "meeting_engine": selected_engine,
                "source_line": resolved_action.source_line,
                "unresolved_owner": bool(resolved_action.unresolved_owner),
                "extraction_mode": extraction_mode,
                "extraction_confidence": extraction_confidence,
                "extractor_confidence": report_confidences.get("extractor"),
                "verifier_confidence": report_confidences.get("verifier"),
                "planner_confidence": report_confidences.get("planner"),
                "notifier_confidence": report_confidences.get("notifier"),
                "commitment_keywords": list(
                    getattr(resolved_action, "commitment_keywords", ()) or ()
                ),
                "evidence_text": str(getattr(resolved_action, "evidence_text", "") or ""),
            },
        )
        created_commitments.append(
            {
                "commitment_id": commitment.commitment_id,
                "task_id": task.task_id,
                "title": commitment.title,
                "owner": commitment.owner,
                "owner_person_id": commitment.owner_person_id or "",
                "due_date": commitment.due_date or "",
                "status": commitment.status,
                "unresolved_owner": "true" if resolved_action.unresolved_owner else "false",
                "extraction_mode": extraction_mode,
                "extraction_confidence": extraction_confidence,
                "meeting_engine": selected_engine,
                "evidence_text": str(getattr(resolved_action, "evidence_text", "") or ""),
                "commitment_keywords": list(
                    getattr(resolved_action, "commitment_keywords", ()) or ()
                ),
            }
        )
        resolved_actions.append(resolved_action)
    extracted.actions = resolved_actions
    steps.append(
        MeetingWorkflowStep(
            step_id="create_commitments",
            label="Create commitments and follow-up tasks",
            status="completed",
            detail=f"commitments={len(created_commitments)}, tasks={len(created_tasks)}",
        )
    )

    followups_artifact = inbox_dir / f"meeting_followups_{slug}_{stamp}.md"
    followups_artifact.write_text(
        render_followups_markdown(
            meeting_title=resolved_title,
            meeting_date=resolved_date,
            source_path=str(transcript_file),
            actions=extracted.actions,
            questions=extracted.questions,
            task_ids_by_line=task_ids_by_line,
        ),
        encoding="utf-8",
    )
    steps.append(
        MeetingWorkflowStep(
            step_id="write_followups",
            label="Write follow-ups artifact",
            status="completed",
            detail=f"artifact={followups_artifact.name}",
        )
    )

    actions_by_owner = agentic.actions_by_owner

    ping_artifact: Path | None = None
    if request.ping_owners:
        ping_artifact = inbox_dir / f"meeting_pings_{slug}_{stamp}.md"
        ping_artifact.write_text(
            render_owner_pings_markdown(
                meeting_title=resolved_title,
                meeting_date=resolved_date,
                source_path=str(transcript_file),
                actions_by_owner=actions_by_owner,
            ),
            encoding="utf-8",
        )
        steps.append(
            MeetingWorkflowStep(
                step_id="write_owner_pings",
                label="Write owner ping draft",
                status="completed",
                detail=f"artifact={ping_artifact.name}, owners={len(actions_by_owner)}",
            )
        )
    else:
        steps.append(
            MeetingWorkflowStep(
                step_id="write_owner_pings",
                label="Write owner ping draft",
                status="skipped",
                detail="--no-ping-owners",
            )
        )

    ping_message_ids: list[str] = []
    governed_actions: list[dict[str, str]] = []
    if request.publish_a2a_pings and actions_by_owner:
        if a2a_bus is None:
            steps.append(
                MeetingWorkflowStep(
                    step_id="publish_a2a_pings",
                    label="Publish A2A pings",
                    status="skipped",
                    detail="A2A bus unavailable",
                )
            )
        else:
            auto_send = can_auto_send(ProactivityLevel(request.proactivity_level))
            for owner, owner_actions in actions_by_owner.items():
                owner_person_id = next(
                    (
                        str(item.owner_person_id or "").strip()
                        for item in owner_actions
                        if str(item.owner_person_id or "").strip()
                    ),
                    "",
                )
                action_payload = {
                    "meeting_title": resolved_title,
                    "meeting_date": resolved_date,
                    "source_path": str(transcript_file),
                    "actions": [
                        {
                            "text": item.text,
                            "due_date": item.due_date,
                            "priority": item.priority,
                        }
                        for item in owner_actions
                    ],
                }
                action_record = action_store.create_action(
                    action_type="a2a_publish",
                    title=f"Send meeting follow-up ping to {owner}",
                    target=owner,
                    status="executed" if auto_send else "pending_approval",
                    requires_approval=not auto_send,
                    approval_gate="human_review" if not auto_send else None,
                    approval_status="auto_approved" if auto_send else "pending",
                    policy_level=request.proactivity_level,
                    trace_id=f"meeting:{slug}",
                    source_type="meeting_close",
                    source_ref=str(transcript_file),
                    metadata={
                        "from_agent": request.from_agent,
                        "to_agent": owner,
                        "owner_person_id": owner_person_id,
                        "task": "meeting.followup",
                        "payload": action_payload,
                        "correlation_id": f"meeting:{slug}",
                    },
                )
                if auto_send:
                    message_id = a2a_bus.publish(
                        from_agent=request.from_agent,
                        to_agent=owner,
                        task="meeting.followup",
                        payload=action_payload,
                        correlation_id=f"meeting:{slug}",
                    )
                    ping_message_ids.append(message_id)
                    action_store.update_action(
                        action_record.action_id,
                        status="executed",
                        approval_status="auto_approved",
                        result_ref=message_id,
                        metadata_patch={"published_message_id": message_id},
                    )
                governed_actions.append(
                    {
                        "action_id": action_record.action_id,
                        "action_type": action_record.action_type,
                        "title": action_record.title,
                        "target": action_record.target,
                        "status": "executed" if auto_send else "pending_approval",
                        "approval_status": "auto_approved" if auto_send else "pending",
                        "result_ref": ping_message_ids[-1]
                        if auto_send and ping_message_ids
                        else "",
                    }
                )
            steps.append(
                MeetingWorkflowStep(
                    step_id="publish_a2a_pings",
                    label="Publish A2A pings",
                    status="completed",
                    detail=(
                        f"messages={len(ping_message_ids)}, "
                        f"pending_approval={len([row for row in governed_actions if row['status'] == 'pending_approval'])}"
                    ),
                )
            )
    else:
        steps.append(
            MeetingWorkflowStep(
                step_id="publish_a2a_pings",
                label="Publish A2A pings",
                status="skipped",
                detail="disabled or no owner-tagged actions",
            )
        )

    runtime_record_id = runtime_store.emit(
        RuntimeDecisionRecord(
            decision_key="myra.meeting.extract",
            decision_version="1.0.0",
            output={
                "selected": {
                    "decision_count": len(extracted.decisions),
                    "action_count": len(extracted.actions),
                    "question_count": len(extracted.questions),
                    "commitment_count": len(created_commitments),
                    "catalog_rows": len(catalog_rows),
                    "task_count": len(created_tasks),
                    "ping_owner_count": len(actions_by_owner),
                    "governed_action_count": len(governed_actions),
                }
            },
            confidence=0.8 if extracted.decisions else 0.65,
            rationale={
                "reason_codes": ["MEETING_STRUCTURED_PARSE"],
                "top_factors": ["explicit_markers", "section_heuristics"],
            },
            evidence_refs=[str(transcript_file)],
            metadata={
                "meeting_title": resolved_title,
                "meeting_date": resolved_date,
                "catalog_artifact": str(decision_artifact),
                "followup_artifact": str(followups_artifact),
                "ping_artifact": str(ping_artifact) if ping_artifact else "",
                "project": request.project or "",
                "project_id": request.project_id or "",
                "engine": selected_engine,
                "prompt_store_dir": str(prompt_store_dir) if prompt_store_dir else "",
            },
        ),
        event_log=event_log,
    )
    steps.append(
        MeetingWorkflowStep(
            step_id="emit_runtime_record",
            label="Emit runtime decision record",
            status="completed",
            detail=runtime_record_id,
        )
    )

    event_log.log_event(
        event_type="decisions.meeting.extract",
        actor="user",
        inputs={
            "file": str(transcript_file),
            "meeting_title": resolved_title,
            "meeting_date": resolved_date,
            "project": request.project,
            "project_id": request.project_id,
            "engine": request.engine,
            "adk_model": request.adk_model,
            "ping_owners": request.ping_owners,
            "publish_a2a_pings": request.publish_a2a_pings,
        },
        outputs={
            "decision_count": len(extracted.decisions),
            "action_count": len(extracted.actions),
            "question_count": len(extracted.questions),
            "commitment_count": len(created_commitments),
            "catalog_rows": len(catalog_rows),
            "task_count": len(created_tasks),
            "ping_owner_count": len(actions_by_owner),
            "a2a_ping_count": len(ping_message_ids),
            "governed_action_count": len(governed_actions),
            "runtime_record_id": runtime_record_id,
        },
        artifacts=[
            str(transcript_file),
            str(decision_artifact),
            str(followups_artifact),
            *([str(ping_artifact)] if ping_artifact else []),
        ],
        status="completed",
    )

    return MeetingWorkflowResult(
        meeting_title=resolved_title,
        meeting_date=resolved_date,
        transcript_file=transcript_file,
        decision_artifact=decision_artifact,
        followups_artifact=followups_artifact,
        ping_artifact=ping_artifact,
        decisions_count=len(extracted.decisions),
        actions_count=len(extracted.actions),
        questions_count=len(extracted.questions),
        catalog_rows_count=len(catalog_rows),
        task_count=len(created_tasks),
        ping_owner_count=len(actions_by_owner),
        a2a_ping_count=len(ping_message_ids),
        runtime_record_id=runtime_record_id,
        created_tasks=created_tasks,
        created_commitments=created_commitments,
        governed_actions=governed_actions,
        step_results=steps,
    )


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return slug or "meeting"


def _is_empty_extraction(agentic: Any) -> bool:
    extraction = getattr(agentic, "extraction", None)
    if extraction is None:
        return True
    return (
        len(getattr(extraction, "decisions", []) or []) == 0
        and len(getattr(extraction, "actions", []) or []) == 0
        and len(getattr(extraction, "questions", []) or []) == 0
    )
