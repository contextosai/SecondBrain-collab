"""MeetingCopilotAgent — kernel-native meeting extraction pipeline.

Architecture:
  1. RunContext created with 'meeting' agent + trace IDs
  2. ContextPack declared (ConversationPack, IdentityPack if available)
  3. Tools invoked via ToolExecutor (all read-only, governed)
  4. DecisionRecords emitted for key decisions
  5. MemoryBundle updated (episodic: action items; durable: commitments)
  6. MeetingOutput returned

LLM path (when a provider is available):
  - Provider calls the 5 meeting tools via native function-calling.
  - After all tool calls, a synthesis turn produces structured JSON.
  - Falls back to deterministic path on any provider error or missing API key.

This agent is covered by tests/meeting/test_meeting_copilot.py.
"""

from __future__ import annotations

import json
import time
from typing import Any

from brain.decisions.record import DecisionActorType, DecisionStatus, RuntimeDecisionRecord
from brain.eval.prompt_runtime import generate_with_prompt
from brain.kernel import (
    MemoryBundle,
    RunBudget,
    RunContext,
    SafetyMode,
    ToolExecutor,
    ToolPolicy,
    ToolRegistry,
)
from brain.meeting.models import (
    ActionItem,
    MeetingFollowUp,
    MeetingInput,
    MeetingOutput,
    MeetingRisk,
    Priority,
    RiskLevel,
)
from brain.meeting.tools import (
    MEETING_TOOL_SCHEMAS,
    TOOL_CALLABLES,
    TOOL_SCHEMA_NAME_MAP,
    TOOL_SPECS,
)
from brain.prompts import PromptStore

# ---------------------------------------------------------------------------
# Agent declaration
# ---------------------------------------------------------------------------

AGENT_NAME = "meeting-copilot"
AGENT_VERSION = "1.1.0"

# Decision keys this agent emits
DECISION_KEYS = [
    "support.meeting.extract",
    "support.meeting.followup",
]

# Context packs this agent declares
CONTEXT_PACKS = [
    "ConversationPack",  # recent session context
    "IdentityPack",  # optional — who the participants are
    "PolicyPack",  # optional — org policies
]

# Tool allowlist
TOOL_ALLOWLIST = [
    "meeting.extract_actions",
    "meeting.detect_owners",
    "meeting.extract_risks",
    "meeting.detect_follow_ups",
    "meeting.summarize",
]

_MAX_LLM_TURNS = 8
_PROMPT_STORE = PromptStore(allow_overrides=False)


def _build_registry() -> ToolRegistry:
    """Build a ToolRegistry pre-populated with meeting tools."""
    reg = ToolRegistry()
    for spec in TOOL_SPECS:
        fn = TOOL_CALLABLES.get(spec.tool_id)
        reg.register(spec, fn)
    return reg


def _build_provider():
    """Lazily construct the default provider chain.  Returns None on import error."""
    try:
        from brain.providers import make_provider_chain

        return make_provider_chain(["anthropic", "openai"])
    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None


# ---------------------------------------------------------------------------
# Agent class
# ---------------------------------------------------------------------------


class MeetingCopilotAgent:
    """Meeting extraction agent built on the SecondBrain kernel.

    Tries an LLM-directed tool-calling loop first; silently falls back to the
    deterministic rule-based path when no provider is available or any error
    occurs.

    Declares:
    - ContextPacks: ConversationPack, IdentityPack, PolicyPack
    - Tool allowlist: meeting.* (all read-only)
    - DecisionRecords: support.meeting.extract, support.meeting.followup
    - EvalSuite: tests/meeting/test_meeting_copilot.py
    """

    def __init__(
        self,
        *,
        provider=None,  # LLMProvider | None
        strict_llm: bool = False,
        event_log: Any = None,
        memory_store: Any = None,
        decision_store: Any = None,
    ) -> None:
        self._provider = provider  # None → lazy-build on first use
        self._provider_initialised = provider is not None
        # strict_llm=True → raise on LLM failure instead of falling back silently.
        # Set by callers that explicitly chose a provider (e.g. CLI --provider flag).
        self._strict_llm = strict_llm
        self._registry = _build_registry()
        self._policy = ToolPolicy.normal(
            allowed_tools=set(TOOL_ALLOWLIST),
        )
        self._executor = ToolExecutor(
            registry=self._registry,
            policy=self._policy,
            event_log=event_log,
        )
        self._event_log = event_log
        self._memory_store = memory_store
        self._decision_store = decision_store

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(self, inp: MeetingInput) -> MeetingOutput:
        """Run the full extraction pipeline on *inp*.

        Tries the LLM path first; falls back to deterministic on any error.
        """
        t0 = time.perf_counter()

        ctx = RunContext.create(
            agent_name=AGENT_NAME,
            intent="meeting-extraction",
            user_sid=inp.context.get("user_sid", ""),
            session_id=inp.context.get("session_id", ""),
            safety_mode=SafetyMode.SAFE,
            budget=RunBudget(max_tool_calls=_MAX_LLM_TURNS + len(TOOL_ALLOWLIST) + 2),
        )

        memory = MemoryBundle.create(
            trace_id=ctx.trace_id,
            session_id=ctx.session_id,
            event_log=self._event_log,
            memory_store=self._memory_store,
        )

        if self._strict_llm:
            # Explicit provider — let any failure propagate to the caller.
            result = self._run_with_llm(inp, ctx, memory)
            method = "llm-directed"
        else:
            try:
                result = self._run_with_llm(inp, ctx, memory)
                method = "llm-directed"
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                result = self._run_deterministic(inp, ctx, memory)
                method = "rule-based"

        action_items = result["action_items"]
        risks = result["risks"]
        follow_ups = result["follow_ups"]
        summary = result["summary"]
        participants_detected = result["participants_detected"]
        tool_calls = result["tool_calls"]

        # ── Decision records ───────────────────────────────────────────────
        dr_extract = RuntimeDecisionRecord(
            decision_key="support.meeting.extract",
            status=DecisionStatus.DECIDED,
            actor_type=DecisionActorType.AGENT,
            actor_id=AGENT_NAME,
            output={
                "action_count": len(action_items),
                "risk_count": len(risks),
                "participants": participants_detected,
            },
            rationale={"method": method, "agent": AGENT_NAME},
            lineage={"run_id": ctx.run_id, "trace_id": ctx.trace_id},
            confidence=1.0,
        )
        dr_followup = RuntimeDecisionRecord(
            decision_key="support.meeting.followup",
            status=DecisionStatus.DECIDED,
            actor_type=DecisionActorType.AGENT,
            actor_id=AGENT_NAME,
            output={"follow_up_count": len(follow_ups)},
            rationale={"method": method, "agent": AGENT_NAME},
            lineage={"run_id": ctx.run_id, "trace_id": ctx.trace_id},
        )

        if self._decision_store is not None:
            try:
                self._decision_store.emit(dr_extract)
                self._decision_store.emit(dr_followup)
            except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

        # ── Memory: persist action items to episodic + durable ─────────────
        for ai in action_items:
            key = f"action:{inp.meeting_id}:{ai.item_id}"
            memory.episodic.put(
                key,
                ai.model_dump(),
                source=f"meeting:{inp.meeting_id}",
            )
            if ai.owner and ai.priority in (Priority.HIGH, Priority.CRITICAL):
                memory.durable.put(
                    f"commitment:{ai.owner}:{ai.item_id}",
                    {"description": ai.description, "due_date": ai.due_date},
                    source=f"meeting:{inp.meeting_id}",
                    confidence=0.85,
                )

        latency = (time.perf_counter() - t0) * 1000
        return MeetingOutput(
            meeting_id=inp.meeting_id,
            meeting_title=inp.meeting_title,
            action_items=action_items,
            risks=risks,
            follow_ups=follow_ups,
            summary=summary,
            participants_detected=participants_detected,
            decision_records=[dr_extract.to_dict(), dr_followup.to_dict()],
            trace_id=ctx.trace_id,
            run_id=ctx.run_id,
            latency_ms=latency,
            context_packs_used=CONTEXT_PACKS,
            tool_calls_made=tool_calls,
        )

    # ------------------------------------------------------------------
    # LLM-directed path
    # ------------------------------------------------------------------

    def _get_provider(self):
        """Return the provider, lazily building it if needed."""
        if not self._provider_initialised:
            self._provider = _build_provider()
            self._provider_initialised = True
        return self._provider

    def _run_with_llm(self, inp: MeetingInput, ctx: RunContext, memory: MemoryBundle) -> dict:
        """Tool-calling loop + synthesis turn via LLM provider.

        Raises on any error so the caller can fall back to deterministic.
        """
        provider = self._get_provider()
        if provider is None:
            raise RuntimeError("No LLM provider available")

        runtime = generate_with_prompt(
            provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="meeting.copilot.transcript",
            variables={
                "meeting_title": inp.meeting_title or "(untitled)",
                "transcript": inp.transcript,
            },
            system_prompt_id="meeting.copilot.system",
            tools=MEETING_TOOL_SCHEMAS,
            tool_choice="auto",
            request_text=inp.transcript,
            context_text=inp.transcript,
            callsite="meeting.copilot.tool_loop",
            session_id=ctx.session_id,
            trace_id=ctx.trace_id,
            event_log=self._event_log,
        )
        result = runtime.result
        messages: list[dict[str, Any]] = list(runtime.prompt.messages)

        tool_calls_made = 0
        for _ in range(_MAX_LLM_TURNS):
            if not result.tool_calls:
                break

            # Append assistant's tool-call message
            messages.append(
                {
                    "role": "assistant_tool_calls",
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in result.tool_calls
                    ],
                }
            )

            for tc in result.tool_calls:
                # LLM uses short schema name (e.g. "extract_actions");
                # map back to kernel tool ID ("meeting.extract_actions").
                kernel_id = TOOL_SCHEMA_NAME_MAP.get(tc.name, tc.name)
                tool_result = self._executor.execute(ctx, kernel_id, tc.arguments)
                tool_calls_made += 1
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(tool_result.data if tool_result.success else {}),
                    }
                )

            runtime = generate_with_prompt(
                provider,
                prompt_store=_PROMPT_STORE,
                prompt_id="meeting.copilot.transcript",
                variables={
                    "meeting_title": inp.meeting_title or "(untitled)",
                    "transcript": inp.transcript,
                },
                override_messages=messages,
                tools=MEETING_TOOL_SCHEMAS,
                tool_choice="auto",
                request_text=inp.transcript,
                context_text=inp.transcript,
                callsite="meeting.copilot.tool_loop",
                session_id=ctx.session_id,
                trace_id=ctx.trace_id,
                event_log=self._event_log,
            )
            result = runtime.result

        # Synthesis turn — ask for structured JSON with quality reinforcement
        synthesis_runtime = generate_with_prompt(
            provider,
            prompt_store=_PROMPT_STORE,
            prompt_id="meeting.copilot.synthesis",
            prefix_messages=messages,
            tools=[],
            tool_choice="none",
            request_text=inp.transcript,
            context_text=inp.transcript,
            callsite="meeting.copilot.synthesis",
            session_id=ctx.session_id,
            trace_id=ctx.trace_id,
            event_log=self._event_log,
        )

        raw = (synthesis_runtime.result.text or "").strip()
        # Strip markdown fences if present
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        data = json.loads(raw)
        return _build_result_from_llm(data, tool_calls_made)

    # ------------------------------------------------------------------
    # Deterministic (rule-based) path — original logic
    # ------------------------------------------------------------------

    def _run_deterministic(self, inp: MeetingInput, ctx: RunContext, memory: MemoryBundle) -> dict:
        """Original sequential 5-tool deterministic pipeline."""
        tool_calls = 0

        r_owners = self._executor.execute(
            ctx,
            "meeting.detect_owners",
            {"transcript": inp.transcript},
        )
        tool_calls += 1
        known_participants = r_owners.data.get("owners", []) if r_owners.success else []
        if inp.participants:
            known_participants = sorted(set([*known_participants, *inp.participants]))

        r_actions = self._executor.execute(
            ctx,
            "meeting.extract_actions",
            {"transcript": inp.transcript, "known_participants": known_participants},
        )
        tool_calls += 1

        r_risks = self._executor.execute(
            ctx,
            "meeting.extract_risks",
            {"transcript": inp.transcript},
        )
        tool_calls += 1

        r_followups = self._executor.execute(
            ctx,
            "meeting.detect_follow_ups",
            {"transcript": inp.transcript},
        )
        tool_calls += 1

        r_summary = self._executor.execute(
            ctx,
            "meeting.summarize",
            {"transcript": inp.transcript, "title": inp.meeting_title},
        )
        tool_calls += 1

        action_items = _parse_actions(r_actions)
        risks = _parse_risks(r_risks)
        follow_ups = _parse_follow_ups(r_followups)
        summary = r_summary.data.get("summary", "") if r_summary.success else ""
        action_participants = (
            r_actions.data.get("participants_detected", []) if r_actions.success else []
        )
        summary_participants = r_summary.data.get("participants", []) if r_summary.success else []
        participants_detected = sorted(
            {*known_participants, *action_participants, *summary_participants}
        )

        return {
            "action_items": action_items,
            "risks": risks,
            "follow_ups": follow_ups,
            "summary": summary,
            "participants_detected": participants_detected,
            "tool_calls": tool_calls,
        }


# ---------------------------------------------------------------------------
# LLM result builder
# ---------------------------------------------------------------------------


def _build_result_from_llm(data: dict, tool_calls: int) -> dict:
    """Convert parsed LLM JSON into typed model lists."""
    action_items = [
        ActionItem(
            description=a.get("description", ""),
            owner=a.get("owner", ""),
            due_date=a.get("due_date", ""),
            priority=_safe_priority(a.get("priority", "medium")),
            extraction_mode="llm",
            extraction_confidence=_safe_confidence(a.get("confidence"), 0.85),
            commitment_keywords=a.get("commitment_keywords", []),
            evidence_text=a.get("evidence_text", ""),
        )
        for a in data.get("action_items", [])
        if a.get("description", "").strip()
    ]
    risks = [
        MeetingRisk(
            description=r.get("description", ""),
            level=_safe_risk(r.get("level", "medium")),
            evidence_text=r.get("evidence_text", ""),
        )
        for r in data.get("risks", [])
        if r.get("description", "").strip()
    ]
    follow_ups = [
        MeetingFollowUp(
            topic=f.get("topic", ""),
            requested_by=f.get("requested_by", ""),
            suggested_format=f.get("suggested_format", "async thread"),
        )
        for f in data.get("follow_ups", [])
        if f.get("topic", "").strip()
    ]
    return {
        "action_items": action_items,
        "risks": risks,
        "follow_ups": follow_ups,
        "summary": data.get("summary", ""),
        "participants_detected": data.get("participants_detected", []),
        "tool_calls": tool_calls,
    }


# ---------------------------------------------------------------------------
# Model builders from tool results (deterministic path)
# ---------------------------------------------------------------------------


def _parse_actions(result: Any) -> list[ActionItem]:
    if not result.success:
        return []
    return [
        ActionItem(
            description=a.get("description", ""),
            owner=a.get("owner", ""),
            due_date=a.get("due_date", ""),
            priority=_safe_priority(a.get("priority", "medium")),
            extraction_mode="rules",
            extraction_confidence=0.72,
            commitment_keywords=a.get("commitment_keywords", []),
            evidence_text=a.get("evidence_text", ""),
        )
        for a in result.data.get("actions", [])
        if a.get("description", "").strip()
    ]


def _parse_risks(result: Any) -> list[MeetingRisk]:
    if not result.success:
        return []
    return [
        MeetingRisk(
            description=r.get("description", ""),
            level=_safe_risk(r.get("level", "medium")),
            evidence_text=r.get("evidence_text", ""),
        )
        for r in result.data.get("risks", [])
        if r.get("description", "").strip()
    ]


def _parse_follow_ups(result: Any) -> list[MeetingFollowUp]:
    if not result.success:
        return []
    return [
        MeetingFollowUp(
            topic=f.get("topic", ""),
            requested_by=f.get("requested_by", ""),
            suggested_format=f.get("suggested_format", "async thread"),
        )
        for f in result.data.get("follow_ups", [])
        if f.get("topic", "").strip()
    ]


def _safe_priority(value: str) -> Priority:
    try:
        return Priority(value.lower())
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return Priority.MEDIUM


def _safe_risk(value: str) -> RiskLevel:
    try:
        return RiskLevel(value.lower())
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return RiskLevel.MEDIUM


def _safe_confidence(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return default


# ---------------------------------------------------------------------------
# Convenience function
# ---------------------------------------------------------------------------


def run_meeting_copilot(
    transcript: str,
    *,
    title: str = "",
    participants: list[str] | None = None,
    context: dict[str, Any] | None = None,
    provider=None,
    strict_llm: bool = False,
) -> MeetingOutput:
    """One-shot helper: run MeetingCopilotAgent on a transcript string."""
    agent = MeetingCopilotAgent(provider=provider, strict_llm=strict_llm)
    inp = MeetingInput(
        transcript=transcript,
        meeting_title=title,
        participants=participants or [],
        context=context or {},
    )
    return agent.run(inp)
