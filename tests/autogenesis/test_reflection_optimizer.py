"""Tests for ReflectionOptimizer (LLM-backed Reflect + Improve)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.autogenesis.rspl.entity import (
    EntityType,
    ResourceEntity,
    ResourceRecord,
)
from brain.autogenesis.rspl.manager import SimpleContextManager
from brain.autogenesis.rspl.registry import ResourceRegistry
from brain.autogenesis.sepl.optimizers.reflection import (
    ReflectionImprove,
    ReflectionOptimizer,
    ReflectionReflect,
    _parse_json,
)
from brain.autogenesis.sepl.spaces import Hypothesis, Trace
from brain.autogenesis.sepl.variables import VariableLifting


class _StubProvider:
    def __init__(self, response_text: str, *, should_raise: bool = False):
        self._text = response_text
        self._raise = should_raise
        self.calls = 0

    def generate(self, messages, tools, tool_choice="auto", **kwargs):
        self.calls += 1
        if self._raise:
            raise RuntimeError("llm down")
        return SimpleNamespace(text=self._text)


@pytest.fixture
def registry(tmp_path: Path) -> ResourceRegistry:
    reg = ResourceRegistry(tmp_path / "agp.db")
    mgr = SimpleContextManager(EntityType.PROMPT, reg.version_manager)
    reg.bind(mgr)
    mgr.register(
        ResourceRecord(
            entity=ResourceEntity(type=EntityType.PROMPT, name="helper", trainable=True),
            version="v1.0.0",
            impl_descriptor="prompt_store:helper",
            exported_schemas={"text": "old text"},
        )
    )
    return reg


# ── _parse_json edge cases ────────────────────────────────────────────────────


def test_parse_json_handles_fenced_code_blocks() -> None:
    text = '```json\n{"a": 1}\n```'
    assert _parse_json(text) == {"a": 1}


def test_parse_json_extracts_outer_braces_on_garbage() -> None:
    text = 'Sure! Here it is: {"a": 1} — hope that helps.'
    assert _parse_json(text) == {"a": 1}


def test_parse_json_returns_empty_on_unparseable() -> None:
    assert _parse_json("no json here") == {}


# ── ReflectionReflect ─────────────────────────────────────────────────────────


def test_reflection_reflect_parses_llm_targets(registry: ResourceRegistry) -> None:
    response = json.dumps(
        {
            "targets": [{"type": "prompt", "name": "helper", "reason": "wording unclear"}],
            "rationale": "prompt ambiguity caused failure",
            "confidence": 0.72,
        }
    )
    op = ReflectionReflect(_StubProvider(response))
    lifted = VariableLifting(registry).lift(types=[EntityType.PROMPT])
    hyp = op(lifted, Trace(run_id="r"))
    assert len(hyp.targets) == 1
    assert hyp.targets[0].type == EntityType.PROMPT
    assert hyp.confidence == pytest.approx(0.72)


def test_reflection_reflect_on_llm_failure_returns_empty_hypothesis(
    registry: ResourceRegistry,
) -> None:
    op = ReflectionReflect(_StubProvider("", should_raise=True))
    lifted = VariableLifting(registry).lift(types=[EntityType.PROMPT])
    hyp = op(lifted, Trace(run_id="r"))
    assert hyp.targets == []
    assert hyp.confidence == 0.0


def test_reflection_reflect_ignores_unknown_entity_types(
    registry: ResourceRegistry,
) -> None:
    response = json.dumps(
        {
            "targets": [
                {"type": "not_a_real_type", "name": "helper", "reason": "skip"},
                {"type": "prompt", "name": "helper", "reason": "keep"},
            ],
            "rationale": "partial",
            "confidence": 0.5,
        }
    )
    op = ReflectionReflect(_StubProvider(response))
    hyp = op(VariableLifting(registry).lift(types=[EntityType.PROMPT]), Trace(run_id="r"))
    assert len(hyp.targets) == 1
    assert hyp.targets[0].name == "helper"


# ── ReflectionImprove ─────────────────────────────────────────────────────────


def test_reflection_improve_merges_payloads(registry: ResourceRegistry) -> None:
    response = json.dumps(
        {
            "edits": [
                {
                    "type": "prompt",
                    "name": "helper",
                    "payload": {"text": "new text"},
                    "rationale": "clearer wording",
                }
            ],
            "summary": "rewrote prompt",
        }
    )
    op = ReflectionImprove(_StubProvider(response))
    lifted = VariableLifting(registry).lift(types=[EntityType.PROMPT])
    mod = op(lifted, Trace(run_id="r"), Hypothesis())
    assert len(mod.edits) == 1
    edit = mod.edits[0]
    assert edit.payload["text"] == "new text"


def test_reflection_improve_rejects_edits_for_unselected_variables(
    registry: ResourceRegistry,
) -> None:
    response = json.dumps(
        {
            "edits": [
                {
                    "type": "prompt",
                    "name": "ghost",
                    "payload": {"text": "ignored"},
                }
            ],
            "summary": "bad ref",
        }
    )
    op = ReflectionImprove(_StubProvider(response))
    lifted = VariableLifting(registry).lift(types=[EntityType.PROMPT])
    mod = op(lifted, Trace(run_id="r"), Hypothesis())
    assert mod.edits == []


def test_reflection_optimizer_bundle_shares_provider(
    registry: ResourceRegistry,
) -> None:
    provider = _StubProvider('{"targets": [], "rationale": "ok", "confidence": 0.1}')
    bundle = ReflectionOptimizer(provider)
    assert bundle.reflect is not None
    assert bundle.improve is not None
    bundle.reflect(VariableLifting(registry).lift(types=[EntityType.PROMPT]), Trace(run_id="r"))
    assert provider.calls == 1
