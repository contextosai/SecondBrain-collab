"""Procedural memory capture — agent trajectory → durable LTM row."""

from __future__ import annotations

import json

from brain.memory.procedural import (
    PROCEDURAL_CATEGORY,
    ProceduralMemoryExtractor,
)
from brain.providers.base import ProviderResult

from tests.memory.helpers import memory_store


class _FakeProvider:
    def __init__(self, payload: dict):
        self.payload = payload
        self.last_messages = None

    def generate(self, messages, tools, tool_choice="auto", stream=False, timeout_s=60):
        _ = (tools, tool_choice, stream, timeout_s)
        self.last_messages = messages
        return ProviderResult(text=json.dumps(self.payload), tool_calls=[])


def test_procedural_capture_creates_ltm_row(test_env):
    _ = test_env
    store = memory_store()
    payload = {
        "objective": "Run the failing flake test and pin down the cause",
        "body": (
            "# Objective\nRun the failing flake test\n\n"
            "# Steps\n1. Ran pytest -k flake — got AssertionError on line 42\n"
            "2. Reproduced locally with same seed\n"
            "3. Patched fixture; tests pass\n\n"
            "# Errors and recoveries\n- AssertionError → fixture had a stale cache\n\n"
            "# Final state\nFlake test passes deterministically"
        ),
        "entities": ["pytest", "fixture"],
        "tools_used": ["pytest"],
        "outcome": "success",
        "confidence": 0.85,
    }
    provider = _FakeProvider(payload)
    extractor = ProceduralMemoryExtractor(store, llm_provider=provider)

    result = extractor.capture(
        agent_name="test_agent",
        messages=[{"role": "user", "content": "fix the flake"}],
        session_id="sess_proc_1",
    )

    assert result.memory_id is not None
    assert result.objective.startswith("Run the failing flake test")
    assert result.outcome == "success"
    assert "pytest" in result.tools_used

    stored = store.ltm_get(result.memory_id)
    assert stored is not None
    assert stored.category == PROCEDURAL_CATEGORY
    assert stored.metadata.get("agent") == "test_agent"
    assert stored.metadata.get("outcome") == "success"
    assert "pytest" in stored.entities


def test_procedural_capture_dry_run_does_not_persist(test_env):
    _ = test_env
    store = memory_store()
    provider = _FakeProvider(
        {
            "objective": "investigate",
            "body": "# Objective\ninvestigate\n\n# Steps\n1. Looked",
            "entities": [],
            "tools_used": [],
            "outcome": "partial",
            "confidence": 0.4,
        }
    )
    extractor = ProceduralMemoryExtractor(store, llm_provider=provider)

    result = extractor.capture(
        agent_name="agentX",
        messages=[{"role": "user", "content": "investigate"}],
        dry_run=True,
    )
    assert result.memory_id is None
    assert result.outcome == "partial"
    # Nothing persisted to the procedural category.
    rows = store.ltm_list(category=PROCEDURAL_CATEGORY, limit=50)
    assert rows == []


def test_procedural_capture_handles_empty_body_gracefully(test_env):
    _ = test_env
    store = memory_store()
    provider = _FakeProvider(
        {"objective": "x", "body": "", "outcome": "unknown", "confidence": 0.0}
    )
    extractor = ProceduralMemoryExtractor(store, llm_provider=provider)

    result = extractor.capture(
        agent_name="agentY",
        messages=[{"role": "user", "content": "do stuff"}],
    )
    assert result.memory_id is None
    assert result.body == ""
