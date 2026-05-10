"""Fixture utilities for offline AutoData evaluation.

Used by tests AND the autotune ``autodata`` lane evaluator. The autotune
runner can't burn real LLM calls every cycle, so the fixture carries the
routed solver/judge/QV responses needed to score a variant deterministically.

A fixture YAML file looks like:

    name: autodata.smoke
    sources:
      - id: paper-01
        title: "Toy paper"
        text: |
          Lorem ipsum...
        responses:
          challenger: |
            {"question": "...", "context": "...", "reference_answer": "...",
             "rubric": {"criteria": [...]}}
          qv: '{"passed": true, "issues": []}'
          weak_score: 0.40         # judge score for weak solver responses
          strong_score: 0.80       # judge score for strong solver responses
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import yaml

from brain.providers.base import LLMProvider, ProviderResult, StreamEvent


# ──────────────────────────────────────────────────────────────────────────────
# Stub provider


class StubProvider(LLMProvider):
    """Routed deterministic provider — picks a response by inspecting messages.

    The router is a callable ``(messages) -> str``. Tests and the autotune
    evaluator can plug in different routers without touching call sites.
    """

    def __init__(self, route: "callable[[list[dict[str, Any]]], str]") -> None:
        self._route = route
        self.calls = 0

    @property
    def name(self) -> str:
        return "stub"

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
        response_schema: dict[str, Any] | None = None,
        thinking_budget_tokens: int = 0,
        **kwargs: Any,
    ) -> ProviderResult:
        self.calls += 1
        return ProviderResult(text=self._route(messages))

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
    ) -> Iterator[StreamEvent]:
        result = self.generate(
            messages=messages, tools=tools, tool_choice=tool_choice, timeout_s=timeout_s
        )
        if result.text:
            yield StreamEvent(type="text_delta", text=result.text)
        yield StreamEvent(type="done")


# ──────────────────────────────────────────────────────────────────────────────
# Fixture model


@dataclass
class FixtureSource:
    id: str
    title: str
    text: str
    challenger_response: str
    qv_response: str
    weak_score: float
    strong_score: float
    weak_response: str = "log n"
    strong_response: str = "THOUGHT: each level halves. ANSWER: log n."


@dataclass
class AutoDataFixture:
    name: str
    sources: list[FixtureSource] = field(default_factory=list)


def load_fixture(path: Path) -> AutoDataFixture:
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    name = str(payload.get("name") or path.stem)
    sources_raw = payload.get("sources") or []
    sources: list[FixtureSource] = []
    for raw in sources_raw:
        sources.append(
            FixtureSource(
                id=str(raw.get("id") or ""),
                title=str(raw.get("title") or ""),
                text=str(raw.get("text") or ""),
                challenger_response=str((raw.get("responses") or {}).get("challenger") or ""),
                qv_response=str((raw.get("responses") or {}).get("qv") or ""),
                weak_score=float((raw.get("responses") or {}).get("weak_score", 0.4)),
                strong_score=float((raw.get("responses") or {}).get("strong_score", 0.8)),
                weak_response=str((raw.get("responses") or {}).get("weak_response") or "log n"),
                strong_response=str(
                    (raw.get("responses") or {}).get("strong_response")
                    or "THOUGHT: each level halves. ANSWER: log n."
                ),
            )
        )
    return AutoDataFixture(name=name, sources=sources)


# ──────────────────────────────────────────────────────────────────────────────
# Router factory


def _system(messages: list[dict[str, Any]]) -> str:
    for m in messages:
        if m.get("role") == "system":
            return str(m.get("content") or "")
    return ""


def _user(messages: list[dict[str, Any]]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return str(m.get("content") or "")
    return ""


def make_fixture_router(fixture: AutoDataFixture):
    """Return a stateful router that answers per-source.

    Solver and judge messages don't carry the source id, so we can't pick
    the right source from one message in isolation. Instead we *latch* the
    active source on every challenger call (the only call that contains
    the source id) and reuse it for all subsequent QV/solver/judge calls
    until the next challenger call. This mirrors the loop's actual
    execution order: per source, challenger first, then QV/solvers/judge.
    """

    sources = {s.id: s for s in fixture.sources}
    if not sources:
        raise ValueError(f"fixture {fixture.name} has no sources")

    # Closure-captured state: the active source for the current sweep step.
    state: dict[str, FixtureSource] = {"active": next(iter(sources.values()))}

    def _latch_from_challenger(messages: list[dict[str, Any]]) -> FixtureSource:
        usr = _user(messages)
        # Prefer SOURCE ID line; fall back to first matching source id.
        for sid, src in sources.items():
            if f"SOURCE ID:" in usr and sid in usr:
                state["active"] = src
                return src
        for sid, src in sources.items():
            if sid in usr:
                state["active"] = src
                return src
        return state["active"]

    def route(messages: list[dict[str, Any]]) -> str:
        sys = _system(messages).lower()
        usr = _user(messages).lower()

        if "challenger" in sys:
            src = _latch_from_challenger(messages)
            return src.challenger_response

        src = state["active"]
        if "quality verifier" in sys:
            return src.qv_response
        if "judge" in sys:
            # Tag-route by which solver scaffold the user payload came from.
            if "thought:" in usr or "step by step" in usr:
                return json.dumps({"score": src.strong_score})
            return json.dumps({"score": src.weak_score})
        if "step by step" in sys:
            return src.strong_response
        # weak solver default
        return src.weak_response

    return route


__all__ = [
    "AutoDataFixture",
    "FixtureSource",
    "StubProvider",
    "load_fixture",
    "make_fixture_router",
]
