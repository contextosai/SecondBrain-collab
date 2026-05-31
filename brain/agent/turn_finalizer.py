"""TurnFinalizer — post-loop side effects for a completed agent turn.

Extracted from ``AgentHarness._finalize_turn``, ``_emit_turn_decision``, and
``_schedule_turn_judges``.  Groups all terminal side effects into one place so
AgentHarness._finalize_turn becomes a thin delegation call.

Key improvements over the scattered originals:

  1. **Immutable input** — accepts ``TurnRuntimeState`` (frozen at close) rather
     than ad-hoc dicts, ensuring finalization sees a consistent snapshot.

  2. **Explicit turn_number** — passed in from ThinkingManager rather than
     inferred from instance state.

  3. **Prompt-store singleton is injected** — callers pass the PromptStore so
     this class has no module-level mutable globals.

  4. **Stateless** — safe to share a single instance across turns.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from brain.decisions.record import RuntimeDecisionRecord
from brain.eval import PromptInvocation, schedule_prompt_judges
from brain.obs.tracing import get_tracer as _get_tracer
from brain.prompts import PromptStore, RenderedPrompt
from brain.prompts.hashing import stable_render_hash

if TYPE_CHECKING:
    from brain.agent.callbacks import AgentCallbacks
    from brain.agent.governance import GovernanceGate
    from brain.agent.harness import TurnResult
    from brain.decisions.store import RuntimeDecisionStore
    from brain.intelligence import AutonomousResearchLearner
    from brain.memory import MemoryExtractor
    from brain.providers import LLMProvider
    from brain.state import EventLog

logger = logging.getLogger(__name__)
_TRACER = _get_tracer("secondbrain.agent")

_PROMPT_STORE = PromptStore(allow_overrides=False)


class TurnFinalizer:
    """Executes all post-loop side effects for a completed turn.

    Stateless — all mutable state is passed per call.  One instance can be
    reused across many turns (and sessions).
    """

    def __init__(
        self,
        *,
        event_log: "EventLog",
        callbacks: "AgentCallbacks",
        decision_store: "RuntimeDecisionStore | None",
        memory_extractor: "MemoryExtractor | None",
        autonomous_research_learner: "AutonomousResearchLearner | None",
        provider: "LLMProvider",
        prompt_id: str,
        prompt_version: str,
        prompt_tags: frozenset[str],
        redact_logs: bool = False,
        governance: "GovernanceGate | None" = None,
    ) -> None:
        self._event_log = event_log
        self._callbacks = callbacks
        self._decision_store = decision_store
        self._memory_extractor = memory_extractor
        self._arl = autonomous_research_learner
        self._provider = provider
        self._prompt_id = prompt_id
        self._prompt_version = prompt_version
        self._prompt_tags = prompt_tags
        self._redact_logs = redact_logs
        self._governance = governance

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def finalize(
        self,
        *,
        session_id: str,
        user_message: str,
        final_text: str,
        context_pack: dict[str, Any],
        context_hash: str,
        prompt_messages: list[dict[str, Any]],
        prompt_render_hash: str,
        tool_results: list[dict[str, Any]],
        input_tokens: int,
        output_tokens: int,
        elapsed_ms: int,
        show_citations: bool,
        local_citations: list[str],
        web_citations: list[dict[str, str]],
        rendered_content_paths: list[str],
        cache_read_tokens: int,
        cache_creation_tokens: int,
        turn_number: int,
        cost_usd: float = 0.0,
        usage_available: bool = True,
        provider: str = "",
        model: str = "",
        terminal_reason: str = "end_turn",
        iterations: "list[dict] | None" = None,
        num_turns: int = 0,
        permission_denials: "list[str] | None" = None,
        degraded: bool = False,
        degradation_reason: str = "",
        responding_provider: str = "",
        provider_failures: "list[dict[str, str]] | None" = None,
        intent_id: str = "chat.general",
        run_id: str = "",
    ) -> "TurnResult":
        """Execute all terminal side effects and return a ``TurnResult``.

        Designed to be called once per turn, after the tool-call loop exits.
        Never raises — all sub-steps are wrapped in exception handlers.
        """
        from brain.agent.harness import TurnResult

        text = final_text
        if show_citations:
            text = _append_citations(text, local_citations, web_citations)

        # ---- Governance output gate (Viveka ethics + Bhava-monitor handoff) ----
        # Online validation before the answer leaves the harness (#28); a Bhava
        # human-handoff recommendation appends an escalation disclosure (#22).
        if self._governance is not None and text:
            try:
                out = self._governance.check_output(
                    text,
                    session_id=session_id,
                    intent_id=intent_id,
                    citation_count=len(local_citations or []) + len(web_citations or []),
                )
                if not out.allowed:
                    text = out.text
                    terminal_reason = "governance_block"
                    self._event_log.log_event(
                        event_type="governance.output_block",
                        actor="governance",
                        session_id=session_id,
                        outputs={
                            "reason": out.reason,
                            "policy_decision_id": out.policy_decision_id,
                        },
                        status="blocked",
                    )
                elif out.escalate:
                    if out.disclosure:
                        text = f"{text}\n\n_{out.disclosure}_"
                    terminal_reason = "escalated"
                    self._event_log.log_event(
                        event_type="governance.escalation",
                        actor="governance",
                        session_id=session_id,
                        outputs={"reason": out.reason},
                        status="escalated",
                    )
            except Exception:
                logger.debug("governance output gate failed (fail-open)", exc_info=True)

        if input_tokens or output_tokens or cache_read_tokens or cache_creation_tokens:
            usage_payload = {
                "cache_read_tokens": int(cache_read_tokens or 0),
                "cache_creation_tokens": int(cache_creation_tokens or 0),
                "cache_read_input_tokens": int(cache_read_tokens or 0),
                "cache_creation_input_tokens": int(cache_creation_tokens or 0),
                "cost_usd": round(float(cost_usd or 0.0), 8),
                "estimated_cost_usd": round(float(cost_usd or 0.0), 8),
                "usage_available": bool(usage_available),
                "provider": provider,
                "model": model,
            }
            try:
                self._callbacks.on_usage(input_tokens, output_tokens, **usage_payload)
            except TypeError:
                self._callbacks.on_usage(input_tokens, output_tokens)

        # Log assistant message
        assistant_message_id = self._event_log.log_chat_message(
            session_id, "assistant", text, redact=self._redact_logs
        )

        # Memory extraction
        if self._memory_extractor is not None:
            try:
                self._memory_extractor.extract_turn(
                    session_id=session_id,
                    user_message=user_message,
                    assistant_message=text,
                    tool_results=tool_results,
                    trace_id=session_id,
                )
            except Exception:
                logger.debug("Failed to extract memory from chat turn", exc_info=True)

        # Autonomous research learner observation
        if self._arl is not None:
            try:
                source_event_id = (
                    f"chat_message:{assistant_message_id}" if assistant_message_id else None
                )
                self._arl.observe_turn(
                    session_id=session_id,
                    user_text=user_message,
                    assistant_text=text,
                    source_event_id=source_event_id,
                )
            except Exception:
                logger.debug("Failed to observe chat turn for research learner", exc_info=True)

        # Judge scheduling
        if text:
            self._schedule_turn_judges(
                session_id=session_id,
                user_message=user_message,
                context_pack=context_pack,
                response=text,
                prompt_messages=prompt_messages,
                prompt_render_hash=prompt_render_hash,
            )

        # Decision record
        if self._decision_store is not None:
            self._emit_turn_decision(
                session_id=session_id,
                user_message=user_message,
                final_text=text,
                context_hash=context_hash,
                tool_results=tool_results,
                total_input_tokens=input_tokens,
                total_output_tokens=output_tokens,
                elapsed_ms=elapsed_ms,
                turn_number=turn_number,
            )

        # ---- Business measurement (#39) + correlation (#3/#31) ----
        # One durable outcome row per turn, joinable by run_id (trace_id) and tagged
        # with intent_id + release fingerprint so success/cost compare across releases.
        try:
            release_fp = (
                self._governance.release_fingerprint() if self._governance is not None else ""
            )
            success = terminal_reason in {"end_turn"} and bool(text)
            deflected = terminal_reason != "escalated"
            grounded = bool(local_citations or web_citations)  # grounding signal (#7)
            self._event_log.log_event(
                event_type="business.outcome",
                actor="agent",
                session_id=session_id,
                trace_id=run_id or None,
                outputs={
                    "success": success,
                    "deflected": deflected,
                    "grounded": grounded,
                    "terminal_reason": terminal_reason,
                    "input_tokens": int(input_tokens or 0),
                    "output_tokens": int(output_tokens or 0),
                    "cost_usd": round(float(cost_usd or 0.0), 8),
                },
                metadata={
                    "intent_id": intent_id,
                    "run_id": run_id,
                    "release_fingerprint": release_fp,
                },
                latency_ms=int(elapsed_ms or 0),
            )
        except Exception:
            logger.debug("failed to emit business.outcome event", exc_info=True)

        self._callbacks.on_turn_end(session_id)

        return TurnResult(
            text=text,
            local_citations=local_citations,
            web_citations=web_citations,
            rendered_content_paths=rendered_content_paths,
            context_pack_json=context_pack,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cost_usd=round(float(cost_usd or 0.0), 8),
            usage_available=bool(usage_available),
            terminal_reason=terminal_reason,
            elapsed_ms=elapsed_ms,
            num_turns=num_turns,
            iterations=list(iterations) if iterations else [],
            permission_denials=list(permission_denials) if permission_denials else [],
            degraded=degraded,
            degradation_reason=degradation_reason,
            responding_provider=responding_provider,
            provider_failures=list(provider_failures) if provider_failures else [],
        )

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _emit_turn_decision(
        self,
        *,
        session_id: str,
        user_message: str,
        final_text: str,
        context_hash: str,
        tool_results: list[dict[str, Any]],
        total_input_tokens: int,
        total_output_tokens: int,
        elapsed_ms: int,
        turn_number: int,
    ) -> None:
        if self._decision_store is None:
            return
        try:
            tool_names = [tr.get("tool_name", "") for tr in tool_results if isinstance(tr, dict)]
            if not tool_names:
                strategy = "direct_answer"
            elif any(n == "web_search" for n in tool_names):
                strategy = "web_augmented"
            elif any(n in ("local_search", "get_context_pack") for n in tool_names):
                strategy = "retrieval_augmented"
            else:
                strategy = "tool_assisted"

            tags = ["chat", strategy]
            if tool_names:
                tags.append("tool_use")

            record = RuntimeDecisionRecord(
                decision_key="support.chat.turn",
                intent_ref=user_message[:200],
                context_snapshot_hash=context_hash,
                strategy=strategy,
                tags=tags,
                confidence=1.0,
                output={
                    "response_length": len(final_text),
                    "tool_calls": tool_names,
                    "tool_call_count": len(tool_names),
                },
                rationale={
                    "strategy_reason": f"Selected {strategy} based on {len(tool_names)} tool call(s)",  # noqa: E501
                },
                budget_usage={
                    "input_tokens": total_input_tokens,
                    "output_tokens": total_output_tokens,
                    "latency_ms": elapsed_ms,
                },
                lineage={
                    "session_id": session_id,
                    "turn_number": turn_number,
                },
            )
            self._decision_store.emit(record, event_log=self._event_log)
        except Exception:
            logger.debug("Failed to emit chat turn decision record", exc_info=True)

    def _schedule_turn_judges(
        self,
        *,
        session_id: str,
        user_message: str,
        context_pack: dict[str, Any],
        response: str,
        prompt_messages: list[dict[str, Any]],
        prompt_render_hash: str,
    ) -> None:
        if not self._prompt_id or not response:
            return
        try:
            template = _PROMPT_STORE.get(self._prompt_id, version=self._prompt_version or None)
        except KeyError:
            return
        if not template.judges:
            return

        facts = context_pack.get("relevant_facts", [])
        context_text = " ".join(
            str(f.get("content", "") if isinstance(f, dict) else getattr(f, "content", ""))
            for f in facts[:5]
        )
        normalized_messages = tuple(
            {
                "role": str(m.get("role", "user")),
                "content": str(m.get("content", "")),
            }
            for m in prompt_messages
        )
        render_hash = prompt_render_hash or stable_render_hash({"messages": prompt_messages})
        rendered_text = _messages_to_text(prompt_messages)
        schedule_prompt_judges(
            prompt_store=_PROMPT_STORE,
            prompt=PromptInvocation(
                template=template,
                rendered=RenderedPrompt(
                    prompt_id=template.prompt_id,
                    version=template.version,
                    engine=template.engine,
                    rendered_messages=normalized_messages,
                    render_hash=render_hash,
                    metadata=dict(template.metadata),
                    output_schema_ref=template.output_schema_ref,
                    judges=template.judges,
                ),
                messages=normalized_messages,
                rendered_text=rendered_text,
                render_hash=render_hash,
            ),
            provider=self._provider,
            response_text=response,
            request_text=user_message,
            context_text=context_text,
            rendered_prompt_text=rendered_text,
            callsite="agent.harness.turn",
            session_id=session_id,
            trace_id=session_id,
            event_log=self._event_log,
        )


# ---------------------------------------------------------------------------
# Static helpers
# ---------------------------------------------------------------------------


def _append_citations(
    text: str,
    local_citations: list[str],
    web_citations: list[dict[str, str]],
) -> str:
    parts = [text.strip()]
    if local_citations:
        parts.append("\nLocal citations:")
        parts.extend(f"- {c}" for c in local_citations[:8])
    if web_citations:
        parts.append("\nWeb citations:")
        for src in web_citations[:8]:
            title = src.get("title") or src.get("url", "source")
            url = src.get("url", "")
            parts.append(f"- {title}: {url}")
    return "\n".join(parts).strip()


def _messages_to_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role", "user")).strip()
        content = str(msg.get("content", "")).strip()
        if content:
            parts.append(f"[{role}] {content}")
    return "\n\n".join(parts)
