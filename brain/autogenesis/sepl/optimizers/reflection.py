"""ReflectionOptimizer — LLM-powered Reflect + Improve (paper §3.2.3).

The dominant SEPL optimizer in the paper's benchmark suite. It reuses
SecondBrain's ``LLMProvider`` abstraction so we inherit the existing
provider fallback chain, retry, safety policy, and budget accounting.

The optimizer owns two operators:

* ``ReflectOp``  — asks the model what looks broken / salvageable given
  the trace and current variables
* ``ImproveOp``  — asks the model for concrete variable rewrites

They share a single provider so callers can wire one LLM for both steps.
If the provider is unreachable or returns malformed JSON, both operators
fall back to safe defaults so the loop still completes.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from ...rspl.entity import EntityType
from ..operators import ImproveOp, ReflectOp
from ..spaces import (
    Hypothesis,
    HypothesisTarget,
    Modification,
    Trace,
    VariableEdit,
)
from ..variables import VariableSet

log = logging.getLogger(__name__)


_REFLECT_SYSTEM = (
    "You are the Reflect operator of the Autogenesis Self-Evolution Protocol. "
    "You inspect an execution trace and a list of evolvable variables and decide "
    "which variables most plausibly caused the observed failure or sub-optimal "
    "outcome. Only select variables that are marked trainable. Answer with STRICT "
    'JSON: {"targets": [{"type": "prompt|agent|tool|env|mem", "name": '
    '"...", "reason": "..."}], "rationale": "...", "confidence": 0.0}'
)

_IMPROVE_SYSTEM = (
    "You are the Improve operator of the Autogenesis Self-Evolution Protocol. "
    "You are given a set of selected variables and a trace of what went wrong. "
    "Propose a *minimal* rewrite for each variable's payload. Preserve all "
    "existing payload keys unless you have a clear reason to change them. "
    'Answer with STRICT JSON: {"edits": [{"type": "...", "name": "...", '
    '"payload": {...}, "rationale": "..."}], "summary": "..."}'
)


# ----------------------------------------------------------------------
# Shared helpers
# ----------------------------------------------------------------------


def _render_trace(trace: Trace) -> str:
    # Keep it compact — traces can be arbitrarily long
    events = trace.events[-15:]
    return json.dumps(
        {
            "run_id": trace.run_id,
            "events": events,
            "metrics": trace.metrics,
            "notes": trace.notes,
        },
        indent=2,
        default=str,
    )


def _render_variables(variables: VariableSet) -> str:
    payload = [
        {
            "type": v.type.value,
            "name": v.name,
            "trainable": v.trainable,
            "payload": v.payload,
        }
        for v in variables.variables
    ]
    return json.dumps(payload, indent=2, default=str)


def _call_llm(provider: Any, system: str, user: str, *, model: str | None = None) -> str:
    """Single message call returning the text body (or ``""`` on failure)."""
    try:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        kwargs: dict[str, Any] = {}
        if model:
            kwargs["model"] = model
        result = provider.generate(messages, tools=[], tool_choice="none", **kwargs)
        return getattr(result, "text", "") or ""
    except Exception as exc:
        log.warning("reflection optimizer: LLM call failed: %s", exc)
        return ""


def _parse_json(text: str) -> dict[str, Any]:
    """Best-effort JSON parse. Strips ```json fences and plain prefixes."""
    if not text:
        return {}
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        # drop opening fence + any closing fence
        lines = [ln for ln in lines if not ln.strip().startswith("```")]
        stripped = "\n".join(lines)
    # Try direct parse first
    try:
        return json.loads(stripped)
    except Exception:
        pass
    # Fallback: extract the outermost { ... } block
    start = stripped.find("{")
    end = stripped.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(stripped[start : end + 1])
        except Exception:
            return {}
    return {}


# ----------------------------------------------------------------------
# Operators
# ----------------------------------------------------------------------


class ReflectionReflect(ReflectOp):
    """LLM-backed Reflect operator."""

    name = "reflect.llm"

    def __init__(self, provider: Any, *, model: str | None = None) -> None:
        self._provider = provider
        self._model = model

    def __call__(self, variables: VariableSet, trace: Trace) -> Hypothesis:
        user = (
            "Trace:\n"
            + _render_trace(trace)
            + "\n\nEvolvable variables:\n"
            + _render_variables(variables)
            + "\n\nRespond with JSON only."
        )
        body = _call_llm(self._provider, _REFLECT_SYSTEM, user, model=self._model)
        parsed = _parse_json(body)
        if not parsed:
            # Safe fallback: mark nothing as a hypothesis — Select falls back
            return Hypothesis(
                targets=[],
                rationale="reflect.llm: no parseable response; falling back",
                confidence=0.0,
            )
        targets: list[HypothesisTarget] = []
        for t in parsed.get("targets", []) or []:
            try:
                type_ = EntityType(t.get("type", ""))
            except Exception:
                continue
            name = t.get("name")
            if not name:
                continue
            targets.append(
                HypothesisTarget(
                    type=type_,
                    name=str(name),
                    reason=str(t.get("reason", "")),
                )
            )
        return Hypothesis(
            targets=targets,
            rationale=str(parsed.get("rationale", "")),
            confidence=float(parsed.get("confidence", 0.5) or 0.5),
        )


class ReflectionImprove(ImproveOp):
    """LLM-backed Improve operator."""

    name = "improve.llm"

    def __init__(self, provider: Any, *, model: str | None = None) -> None:
        self._provider = provider
        self._model = model

    def __call__(
        self,
        selected: VariableSet,
        trace: Trace,
        hypothesis: Hypothesis,
    ) -> Modification:
        user = (
            "Trace:\n"
            + _render_trace(trace)
            + "\n\nHypothesis:\n"
            + json.dumps(hypothesis.to_dict(), indent=2)
            + "\n\nSelected variables to rewrite:\n"
            + _render_variables(selected)
            + "\n\nRespond with JSON only."
        )
        body = _call_llm(self._provider, _IMPROVE_SYSTEM, user, model=self._model)
        parsed = _parse_json(body)
        if not parsed:
            return Modification(
                edits=[],
                summary="improve.llm: no parseable response",
            )
        edits: list[VariableEdit] = []
        by_handle = {(v.type, v.name): v for v in selected.variables}
        for e in parsed.get("edits", []) or []:
            try:
                type_ = EntityType(e.get("type", ""))
            except Exception:
                continue
            name = e.get("name")
            payload = e.get("payload")
            if not name or not isinstance(payload, dict):
                continue
            handle = (type_, str(name))
            # Guard: only touch variables actually selected
            if handle not in by_handle:
                continue
            base = dict(by_handle[handle].payload)
            base.update(payload)  # merge — preserve unknown keys by default
            edits.append(
                VariableEdit(
                    type=type_,
                    name=str(name),
                    payload=base,
                    rationale=str(e.get("rationale", "")),
                )
            )
        return Modification(
            edits=edits,
            summary=str(parsed.get("summary", "")),
        )


# ----------------------------------------------------------------------
# Bundle
# ----------------------------------------------------------------------


@dataclass
class ReflectionOptimizer:
    """Convenience bundle: both operators sharing one provider.

    Usage::

        opt = ReflectionOptimizer(provider)
        loop = EvolutionaryLoop(
            registry,
            reflect=opt.reflect,
            improve=opt.improve,
            evaluate=my_evaluator,
        )
    """

    reflect: ReflectionReflect
    improve: ReflectionImprove

    def __init__(self, provider: Any, *, model: str | None = None) -> None:
        self.reflect = ReflectionReflect(provider, model=model)
        self.improve = ReflectionImprove(provider, model=model)


__all__ = [
    "ReflectionOptimizer",
    "ReflectionReflect",
    "ReflectionImprove",
]
