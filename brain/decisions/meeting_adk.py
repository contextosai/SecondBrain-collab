"""Google ADK-based multi-agent orchestration for meeting workflows."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from brain.prompts import MEETING_ADK_PROMPT_IDS, PromptStore, PromptTemplate
from brain.providers.setup_hints import gemini_missing_key_message, resolve_gemini_api_key

from .meeting import (
    MeetingActionItem,
    MeetingDecision,
    MeetingExtraction,
    MeetingQuestion,
)
from .meeting_agents import AgenticMeetingResult, AgentReport


class _DecisionModel(BaseModel):
    text: str
    owner: str | None = None
    due_date: str | None = None
    rationale: str | None = None


class _ActionModel(BaseModel):
    text: str
    owner: str | None = None
    due_date: str | None = None
    priority: str = "medium"


class _QuestionModel(BaseModel):
    text: str
    owner: str | None = None


class _ExtractorOutput(BaseModel):
    decisions: list[_DecisionModel] = Field(default_factory=list)
    actions: list[_ActionModel] = Field(default_factory=list)
    questions: list[_QuestionModel] = Field(default_factory=list)


class _VerifierOutput(BaseModel):
    decisions: list[_DecisionModel] = Field(default_factory=list)
    actions: list[_ActionModel] = Field(default_factory=list)
    questions: list[_QuestionModel] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class _PlannerOutput(BaseModel):
    actions: list[_ActionModel] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class _OwnerActions(BaseModel):
    owner: str
    actions: list[_ActionModel] = Field(default_factory=list)


class _NotifierOutput(BaseModel):
    owner_actions: list[_OwnerActions] = Field(default_factory=list)
    unassigned_actions: list[_ActionModel] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class MeetingADKPromptPack:
    extractor_instruction: PromptTemplate
    verifier_instruction: PromptTemplate
    planner_instruction: PromptTemplate
    notifier_instruction: PromptTemplate


def load_meeting_adk_prompt_pack(prompt_store: PromptStore | None = None) -> MeetingADKPromptPack:
    store = prompt_store or PromptStore(allow_overrides=False)
    extractor = store.resolve(MEETING_ADK_PROMPT_IDS["extractor_instruction"])
    verifier = store.resolve(MEETING_ADK_PROMPT_IDS["verifier_instruction"])
    planner = store.resolve(MEETING_ADK_PROMPT_IDS["planner_instruction"])
    notifier = store.resolve(MEETING_ADK_PROMPT_IDS["notifier_instruction"])
    return MeetingADKPromptPack(
        extractor_instruction=extractor,
        verifier_instruction=verifier,
        planner_instruction=planner,
        notifier_instruction=notifier,
    )


def adk_runtime_available() -> tuple[bool, str | None]:
    """Report whether ADK orchestration dependencies are available."""
    if not resolve_gemini_api_key():
        return False, gemini_missing_key_message(feature="ADK meeting orchestration")
    try:
        from google.adk.agents import LlmAgent as _LlmAgent  # noqa: F401
        from google.adk.agents import SequentialAgent as _SequentialAgent  # noqa: F401
        from google.adk.runners import Runner as _Runner  # noqa: F401
        from google.adk.sessions import (
            InMemorySessionService as _InMemorySessionService,  # noqa: F401
        )
        from google.genai import types as _types  # noqa: F401
    except Exception as exc:
        return False, f"ADK runtime unavailable: {exc}"
    return True, None


class ADKMeetingAgentOrchestrator:
    """Run a meeting extraction pipeline using native ADK agents."""

    def __init__(
        self,
        *,
        model: str = "gemini-2.5-flash",
        prompt_store: PromptStore | None = None,
    ) -> None:
        self.model = model
        self._prompt_store = prompt_store or PromptStore(allow_overrides=False)

    def run(self, *, transcript_text: str) -> AgenticMeetingResult:
        ok, reason = adk_runtime_available()
        if not ok:
            raise RuntimeError(reason or "ADK runtime unavailable")
        prompt_pack = load_meeting_adk_prompt_pack(self._prompt_store)

        from google.adk.agents import LlmAgent, SequentialAgent
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types as genai_types

        extractor = LlmAgent(
            name="extractor",
            model=self.model,
            description="Extracts decisions, actions, and open questions from transcripts.",
            instruction=prompt_pack.extractor_instruction.text,
            output_schema=_ExtractorOutput,
            output_key="extractor_output",
        )
        verifier = LlmAgent(
            name="verifier",
            model=self.model,
            description="Verifies extraction quality and removes duplicates.",
            instruction=prompt_pack.verifier_instruction.text,
            output_schema=_VerifierOutput,
            output_key="verifier_output",
        )
        planner = LlmAgent(
            name="planner",
            model=self.model,
            description="Creates execution-ready follow-up action payloads.",
            instruction=prompt_pack.planner_instruction.text,
            output_schema=_PlannerOutput,
            output_key="planner_output",
        )
        notifier = LlmAgent(
            name="notifier",
            model=self.model,
            description="Prepares owner-scoped notifications.",
            instruction=prompt_pack.notifier_instruction.text,
            output_schema=_NotifierOutput,
            output_key="notifier_output",
        )

        root = SequentialAgent(
            name="meeting_pipeline",
            description="Sequential meeting processing pipeline.",
            sub_agents=[extractor, verifier, planner, notifier],
        )
        session_service = InMemorySessionService()
        runner = Runner(
            app_name="secondbrain_meeting_pipeline",
            agent=root,
            session_service=session_service,
        )

        user_id = "secondbrain"
        session_id = f"meeting_{uuid.uuid4().hex[:12]}"
        session_service.create_session_sync(
            app_name="secondbrain_meeting_pipeline",
            user_id=user_id,
            session_id=session_id,
        )
        new_message = genai_types.Content(
            role="user",
            parts=[genai_types.Part(text=transcript_text)],
        )
        _ = list(runner.run(user_id=user_id, session_id=session_id, new_message=new_message))

        session = session_service.get_session_sync(
            app_name="secondbrain_meeting_pipeline",
            user_id=user_id,
            session_id=session_id,
        )
        state = dict(session.state) if session and session.state else {}

        extractor_out = _load_output(state, "extractor_output", _ExtractorOutput)
        verifier_out = _load_output(state, "verifier_output", _VerifierOutput)
        planner_out = _load_output(state, "planner_output", _PlannerOutput)
        notifier_out = _load_output(state, "notifier_output", _NotifierOutput)

        decisions = [
            MeetingDecision(
                text=item.text,
                owner=item.owner,
                due_date=item.due_date,
                rationale=item.rationale,
            )
            for item in verifier_out.decisions
        ]
        actions = [
            MeetingActionItem(
                text=item.text,
                owner=item.owner,
                due_date=item.due_date,
                priority=_normalize_priority(item.priority),
                extraction_mode="adk",
                extraction_confidence=0.82,
                evidence_text=item.text,
            )
            for item in planner_out.actions
        ]
        questions = [
            MeetingQuestion(
                text=item.text,
                owner=item.owner,
            )
            for item in verifier_out.questions
        ]

        actions_by_owner: dict[str, list[MeetingActionItem]] = {}
        for group in notifier_out.owner_actions:
            owner = group.owner.strip()
            if not owner:
                continue
            actions_by_owner[owner] = [
                MeetingActionItem(
                    text=item.text,
                    owner=owner,
                    due_date=item.due_date,
                    priority=_normalize_priority(item.priority),
                    extraction_mode="adk",
                    extraction_confidence=0.82,
                    evidence_text=item.text,
                )
                for item in group.actions
            ]

        extraction = MeetingExtraction(
            decisions=decisions,
            actions=actions,
            questions=questions,
        )
        reports = [
            AgentReport(
                agent_id="extractor",
                decision_key="myra.meeting.extractor",
                summary=(
                    f"ADK extractor parsed {len(extractor_out.decisions)} decisions, "
                    f"{len(extractor_out.actions)} actions, {len(extractor_out.questions)} questions."  # noqa: E501
                ),
                confidence=0.86,
                metadata={
                    "decision_count": len(extractor_out.decisions),
                    "action_count": len(extractor_out.actions),
                    "question_count": len(extractor_out.questions),
                    "engine": "adk",
                    "prompt_id": prompt_pack.extractor_instruction.prompt_id,
                    "prompt_version": prompt_pack.extractor_instruction.version,
                    "prompt_source": prompt_pack.extractor_instruction.source,
                },
            ),
            AgentReport(
                agent_id="verifier",
                decision_key="myra.meeting.verifier",
                summary="ADK verifier normalized and de-duplicated extracted outputs.",
                confidence=0.84,
                notes=tuple(verifier_out.notes),
                metadata={
                    "decision_count": len(verifier_out.decisions),
                    "action_count": len(verifier_out.actions),
                    "question_count": len(verifier_out.questions),
                    "engine": "adk",
                    "prompt_id": prompt_pack.verifier_instruction.prompt_id,
                    "prompt_version": prompt_pack.verifier_instruction.version,
                    "prompt_source": prompt_pack.verifier_instruction.source,
                },
            ),
            AgentReport(
                agent_id="planner",
                decision_key="myra.meeting.planner",
                summary=f"ADK planner prepared {len(planner_out.actions)} follow-up tasks.",
                confidence=0.82,
                notes=tuple(planner_out.notes),
                metadata={
                    "task_count": len(planner_out.actions),
                    "engine": "adk",
                    "prompt_id": prompt_pack.planner_instruction.prompt_id,
                    "prompt_version": prompt_pack.planner_instruction.version,
                    "prompt_source": prompt_pack.planner_instruction.source,
                },
            ),
            AgentReport(
                agent_id="notifier",
                decision_key="myra.meeting.notifier",
                summary=f"ADK notifier grouped actions for {len(actions_by_owner)} owners.",
                confidence=0.85,
                notes=tuple(notifier_out.notes),
                metadata={
                    "owner_count": len(actions_by_owner),
                    "unassigned_count": len(notifier_out.unassigned_actions),
                    "engine": "adk",
                    "prompt_id": prompt_pack.notifier_instruction.prompt_id,
                    "prompt_version": prompt_pack.notifier_instruction.version,
                    "prompt_source": prompt_pack.notifier_instruction.source,
                },
            ),
        ]
        return AgenticMeetingResult(
            extraction=extraction,
            actions_by_owner=actions_by_owner,
            reports=reports,
        )


def _load_output(state: dict[str, Any], key: str, model_cls: type[BaseModel]) -> BaseModel:
    raw = state.get(key)
    if raw is None:
        return model_cls()
    if isinstance(raw, str):
        return model_cls.model_validate_json(raw)
    return model_cls.model_validate(raw)


def _normalize_priority(raw: str) -> str:
    value = (raw or "").strip().lower()
    if value in {"low", "medium", "high", "critical"}:
        return value
    return "medium"
