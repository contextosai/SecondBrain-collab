"""LLMPlanner — LLM-directed plan generation.

Sits alongside the deterministic ``TaskPlanner`` in ``brain/tasks/``.
Uses the DEEP model tier via ``ModelRouter`` to produce a structured ``Plan``
from a natural-language goal.  Falls back to a single-step placeholder plan
if the LLM call or JSON parse fails after one retry.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from brain.eval.prompt_runtime import generate_with_prompt
from brain.config import get_settings
from brain.institutional import InstitutionalMemoryStore
from brain.prompts import PromptStore

from .model import Plan, PlanStep

logger = logging.getLogger(__name__)


class LLMPlanner:
    """Generate an execution Plan from a goal using the DEEP model tier.

    Usage::

        from brain.tasks.llm_planner import LLMPlanner
        from brain.kernel.run_context import RunContext

        planner = LLMPlanner()
        plan = planner.plan("Extract action items from my meeting notes", ctx)
    """

    def __init__(
        self,
        router: Any | None = None,
        prompt_registry: Any | None = None,
        event_log: Any | None = None,
    ) -> None:
        # Lazy import to avoid circular deps at module load
        self._router = router
        self._registry = prompt_registry
        self._event_log = event_log
        self._prompt_store = (
            prompt_registry
            if isinstance(prompt_registry, PromptStore)
            else PromptStore(allow_overrides=False)
        )
        self.total_tokens: int = 0  # accumulated across all LLM calls in plan()
        self.input_tokens: int = 0  # input (prompt) tokens — used for accurate cost
        self.output_tokens: int = 0  # output (completion) tokens

    def _get_router(self) -> Any:
        if self._router is None:
            from brain.providers.router import ModelRouter

            self._router = ModelRouter()
        return self._router

    def plan(
        self,
        goal: str,
        ctx: Any,  # RunContext
        available_tool_ids: list[str] | None = None,
        max_iterations: int | None = None,
    ) -> Plan:
        """Generate a Plan for *goal*. Retries once on JSON parse failure.

        *max_iterations* overrides the LLM-suggested iteration count when set.
        """
        self.total_tokens = 0
        self.input_tokens = 0
        self.output_tokens = 0
        tool_ids = available_tool_ids or []
        provider = self._get_router().for_planning()

        raw, in_t, out_t = self._call_llm(
            provider,
            prompt_id="planner.llm.user",
            variables={
                "goal": goal,
                "available_tool_ids_json": json.dumps(tool_ids),
            },
            system_prompt_id="planner.llm.system",
            request_text=goal,
            callsite="tasks.llm_planner.plan",
            ctx=ctx,
        )
        self.input_tokens += in_t
        self.output_tokens += out_t
        self.total_tokens += in_t + out_t
        ctx.budget.add_prompt_tokens(in_t)
        plan = self._try_parse(goal, raw, tool_ids)
        if plan is not None:
            if max_iterations is not None:
                plan.max_iterations = max_iterations
            self._attach_institutional_precedents(plan, ctx)
            logger.debug(
                "LLMPlanner: plan OK (%d steps, %d tokens)", len(plan.steps), self.total_tokens
            )
            return plan

        # Retry with repair hint
        logger.warning("LLMPlanner: parse failed, retrying with repair prompt")
        raw2, in_t2, out_t2 = self._call_llm(
            provider,
            prompt_id="planner.llm.repair",
            variables=None,
            system_prompt_id="planner.llm.system",
            request_text=goal,
            callsite="tasks.llm_planner.repair",
            prefix_messages=[{"role": "assistant", "content": raw}],
            ctx=ctx,
        )
        self.input_tokens += in_t2
        self.output_tokens += out_t2
        self.total_tokens += in_t2 + out_t2
        ctx.budget.add_prompt_tokens(in_t2)
        plan = self._try_parse(goal, raw2, tool_ids)
        if plan is not None:
            if max_iterations is not None:
                plan.max_iterations = max_iterations
            self._attach_institutional_precedents(plan, ctx)
            return plan

        logger.warning("LLMPlanner: both attempts failed — using fallback plan")
        plan = self._fallback(goal)
        self._attach_institutional_precedents(plan, ctx)
        return plan

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _call_llm(
        self,
        provider: Any,
        *args: Any,
        prompt_id: str | None = None,
        variables: dict[str, Any] | None = None,
        system_prompt_id: str | None = None,
        request_text: str | None = None,
        callsite: str = "",
        prefix_messages: list[dict[str, Any]] | None = None,
        ctx: Any | None = None,
    ) -> tuple[str, int, int]:
        """Call the LLM and return ``(text, input_tokens, output_tokens)``.

        Supports both the current prompt-runtime call style and the older
        direct-provider private test hook:
        ``_call_llm(provider, system_prompt, messages)``.
        """
        if prompt_id is None and len(args) == 2:
            system_prompt = str(args[0] or "")
            messages = list(args[1] or [])
            try:
                result = provider.generate(
                    messages=[{"role": "system", "content": system_prompt}, *messages],
                    tools=[],
                    tool_choice="none",
                )
                return (
                    getattr(result, "text", "") or "",
                    int(getattr(result, "input_tokens", 0) or 0),
                    int(getattr(result, "output_tokens", 0) or 0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("LLMPlanner: LLM call failed: %s", exc)
                return "", 0, 0

        if prompt_id is None:
            raise TypeError("prompt_id is required for prompt-runtime LLM calls")

        try:
            runtime = generate_with_prompt(
                provider,
                prompt_store=self._prompt_store,
                prompt_id=prompt_id,
                variables=variables,
                system_prompt_id=system_prompt_id,
                prefix_messages=prefix_messages,
                tools=[],
                tool_choice="none",
                request_text=request_text or "",
                callsite=callsite,
                session_id=getattr(ctx, "session_id", None),
                trace_id=getattr(ctx, "trace_id", None),
                event_log=self._event_log,
            )
            result = runtime.result
            return result.text or "", result.input_tokens, result.output_tokens
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLMPlanner: LLM call failed: %s", exc)
            return "", 0, 0

    def _try_parse(self, goal: str, raw: str, tool_ids: list[str]) -> Plan | None:
        text = raw.strip()
        if not text:
            return None
        if text.startswith("```"):
            lines = text.splitlines()
            text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
        data = _parse_json(text)
        if not isinstance(data, dict):
            return None
        return self._normalize_plan(goal, data, tool_ids)

    def _normalize_plan(self, goal: str, data: dict[str, Any], tool_ids: list[str]) -> Plan | None:
        raw_steps = data.get("steps", [])
        if not isinstance(raw_steps, list):
            return None
        raw_stop_conditions = data.get("stop_conditions", [])
        if not isinstance(raw_stop_conditions, list):
            raw_stop_conditions = []
        stop_conditions = [str(item).strip() for item in raw_stop_conditions if str(item).strip()]
        max_iterations = _coerce_max_iterations(data.get("max_iterations", 5))
        allowed_tools = set(tool_ids)
        steps: list[PlanStep] = []
        seen_ids: set[str] = set()
        for i, s in enumerate(raw_steps):
            if not isinstance(s, dict):
                continue
            raw_id = str(s.get("step_id", "")).strip()
            step_id = raw_id or f"s{i + 1}"
            if step_id in seen_ids:
                step_id = self._next_step_id(seen_ids, start=i + 1)
            seen_ids.add(step_id)

            description = str(s.get("description", "")).strip() or f"Plan step {i + 1}"
            tool_id = s.get("tool_id") or None
            if tool_id is not None:
                tool_id = str(tool_id).strip() or None
            if tool_id is not None and allowed_tools and tool_id not in allowed_tools:
                logger.warning("LLMPlanner: dropping unsupported tool_id %r", tool_id)
                tool_id = None
            if tool_id is not None and not allowed_tools:
                logger.warning(
                    "LLMPlanner: dropping tool_id %r because no tools were provided", tool_id
                )
                tool_id = None

            args = s.get("args", {})
            if not isinstance(args, dict):
                args = {}

            depends_on = [
                str(dep).strip()
                for dep in s.get("depends_on", [])
                if isinstance(dep, str) and str(dep).strip()
            ]

            success_criteria = str(s.get("success_criteria", "") or "").strip()
            steps.append(
                PlanStep(
                    step_id=step_id,
                    description=description,
                    tool_id=tool_id,
                    args=args,
                    depends_on=depends_on,
                    success_criteria=success_criteria,
                )
            )

        if not steps:
            if raw_steps:
                return None
            return Plan(
                goal=goal,
                steps=[],
                stop_conditions=stop_conditions,
                max_iterations=max_iterations,
            )

        valid_ids = {step.step_id for step in steps}
        for step in steps:
            cleaned: list[str] = []
            for dep in step.depends_on:
                if dep == step.step_id or dep not in valid_ids or dep in cleaned:
                    continue
                cleaned.append(dep)
            step.depends_on = cleaned

        return Plan(
            goal=goal,
            steps=steps,
            stop_conditions=stop_conditions,
            max_iterations=max_iterations,
        )

    @staticmethod
    def _attach_institutional_precedents(plan: Plan, ctx: Any) -> None:
        tool_ids = [str(step.tool_id) for step in plan.steps if step.tool_id]
        if not tool_ids:
            return
        context = InstitutionalMemoryStore(get_settings().paths.db_path).planning_context_for_tools(
            tool_ids,
            protocol_id="constitutional_society_v1",
        )
        if not context:
            return
        refs: list[str] = []
        notes: list[str] = []
        for tool_id in tool_ids:
            payload = context.get(tool_id)
            if not payload:
                continue
            refs.extend([str(ref) for ref in payload.get("record_refs", []) if str(ref)])
            notes.extend([str(note) for note in payload.get("notes", []) if str(note)])
        plan.verification_refs = _dedupe_strings(refs)
        plan.uncertainty = _dedupe_strings(notes)
        if hasattr(ctx, "metadata") and isinstance(ctx.metadata, dict):
            ctx.metadata["institutional_planning_precedents"] = context
            ctx.metadata["institutional_precedent_refs"] = list(plan.verification_refs)

    @staticmethod
    def _next_step_id(seen_ids: set[str], start: int) -> str:
        candidate_index = max(1, start)
        while True:
            candidate = f"s{candidate_index}"
            if candidate not in seen_ids:
                return candidate
            candidate_index += 1

    def _fallback(self, goal: str) -> Plan:
        return Plan(
            goal=goal,
            steps=[
                PlanStep(
                    step_id="s1",
                    description=f"Attempt: {goal}",
                    success_criteria="Result is non-empty",
                )
            ],
            max_iterations=1,
        )

    def _get_system_prompt(self) -> str:
        if self._registry is not None and hasattr(self._registry, "get"):
            for prompt_id in ("planner.llm.system", "agentic.planner.system"):
                try:
                    template = self._registry.get(prompt_id)
                    return template.text
                except Exception:  # noqa: BLE001
                    continue
        return self._prompt_store.resolve("planner.llm.system").text


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end])
            except json.JSONDecodeError:
                pass
    return None


def _dedupe_strings(values: list[str] | tuple[str, ...] | set[str] | object) -> list[str]:
    if not isinstance(values, (list, tuple, set)):
        return []
    deduped: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped


def _coerce_max_iterations(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 5
    return min(5, max(1, parsed))
