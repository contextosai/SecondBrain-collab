"""TurnReport + ViewSpec — canonical response envelope for every agent turn.

Every agent produces a TurnReport; ViewSpec decides what to print.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

# ── Section names ────────────────────────────────────────────────────
Section = Literal["content", "context", "composition", "consideration", "plan", "answer"]

# ── ViewSpec presets ─────────────────────────────────────────────────

PRESETS: dict[str, set[str]] = {
    "user": {"answer"},
    "debug": {"answer", "content", "context", "composition", "consideration", "plan"},
    "audit": {"answer", "content", "consideration"},
    "ops": {"answer", "composition", "plan"},
}


@dataclass(frozen=True)
class ViewSpec:
    sections: frozenset[str] = frozenset({"answer"})
    redact: bool = True  # redact embeddings / large vectors
    max_chars: int = 4000  # truncate large JSON blobs


def resolve_view(
    preset: str | None = None,
    show: str | None = None,
    hide: str | None = None,
    *,
    base_spec: ViewSpec | None = None,
) -> ViewSpec:
    """Merge preset + incremental show/hide.

    If base_spec is provided (e.g., the session's current ViewSpec),
    we start from its sections; otherwise from the preset or "user".
    """
    if base_spec is not None and preset is None:
        sections: set[str] = set(base_spec.sections)
    else:
        sections = set(PRESETS.get(preset or "user", {"answer"}))
    if show:
        sections |= {s.strip() for s in show.split(",") if s.strip()}
    if hide:
        sections -= {s.strip() for s in hide.split(",") if s.strip()}
    return ViewSpec(
        sections=frozenset(sections),
        redact=base_spec.redact if base_spec else True,
    )


# ── TurnReport wrapper types ─────────────────────────────────────────


@dataclass
class ToolCallTrace:
    tool: str
    input: dict[str, Any]
    output: dict[str, Any] | None = None
    ok: bool = True
    latency_ms: int | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None or k in {"ok"}}


@dataclass
class CompositionBlock:
    """Wraps the CognitiveTrace + ExecutionPlan already in CognitiveResult."""

    plan: dict[str, Any] | None = None  # ExecutionPlan.to_dict()-like
    tool_trace: list[ToolCallTrace] = field(default_factory=list)
    verifier: list[dict[str, Any]] = field(default_factory=list)
    phases: list[dict[str, Any]] = field(default_factory=list)  # CognitivePhase dicts

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan": self.plan,
            "tool_trace": [t.to_dict() for t in self.tool_trace],
            "verifier": self.verifier,
            "phases": self.phases,
        }


@dataclass
class ConsiderationBlock:
    """Per-turn decisions + outcome hooks."""

    decisions: list[dict[str, Any]] = field(default_factory=list)
    applied_preferences: dict[str, Any] = field(default_factory=dict)
    outcome_hooks: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class TurnReport:
    """Single envelope every agent turn produces."""

    final_answer: str
    # 4-C layers (None = not computed / not requested)
    content: dict[str, Any] | None = None  # ContentBundle.to_dict()
    context: dict[str, Any] | None = None  # CompiledContextPack.to_dict()
    composition: CompositionBlock | None = None
    consideration: ConsiderationBlock | None = None
    # Surface-level fields for quick rendering
    intent: str = ""
    confidence: float = 0.0
    recommendations: list[dict[str, Any]] = field(default_factory=list)
    follow_up_questions: list[str] = field(default_factory=list)
    sub_agent_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Tracing
    meta: dict[str, Any] = field(default_factory=dict)  # run_id, model, latency_ms

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "final_answer": self.final_answer,
            "intent": self.intent,
            "confidence": self.confidence,
            "recommendations": self.recommendations,
            "follow_up_questions": self.follow_up_questions,
            "sub_agent_outputs": self.sub_agent_outputs,
            "meta": self.meta,
        }
        if self.content is not None:
            d["content"] = self.content
        if self.context is not None:
            d["context"] = self.context
        if self.composition is not None:
            d["composition"] = self.composition.to_dict()
        if self.consideration is not None:
            d["consideration"] = self.consideration.to_dict()
        return d
