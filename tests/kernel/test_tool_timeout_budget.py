"""Tool execution budget regression tests.

The previous 5s default with a 60s ceiling was chosen for cheap local tools and
sits below the floor of model inference. With it, ``sb ask --provider ollama``
could not finish a synthesis: it reported
``[LLM unavailable: Tool execution exceeded timeout of 5000ms.]`` and listed
retrieved context instead of answering. The budget has to accommodate the
slowest sanctioned backend, and a local model is a first-class backend here.
"""

from __future__ import annotations

import pytest

from brain.kernel.contracts import (
    DEFAULT_TOOL_TIMEOUT_MS,
    MAX_TOOL_TIMEOUT_MS,
    MIN_TOOL_TIMEOUT_MS,
    default_tool_timeout_ms,
)


@pytest.fixture(autouse=True)
def _clear_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SB_TOOL_TIMEOUT_MS", raising=False)


def test_default_budget_accommodates_local_inference() -> None:
    """A single local generation measures seconds, not milliseconds."""
    assert default_tool_timeout_ms() == DEFAULT_TOOL_TIMEOUT_MS
    assert DEFAULT_TOOL_TIMEOUT_MS >= 60_000, (
        "the default must leave room for one local model call plus overhead; "
        "below this, model-backed tools cannot complete at all"
    )


def test_ceiling_allows_declaring_a_local_inference_budget() -> None:
    """60s could not express a realistic budget for a larger local model."""
    assert MAX_TOOL_TIMEOUT_MS > 60_000


def test_operators_can_tighten_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raising the default must not remove the ability to restore a tight one."""
    monkeypatch.setenv("SB_TOOL_TIMEOUT_MS", "5000")
    assert default_tool_timeout_ms() == 5_000


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "abc", "12.5", str(MIN_TOOL_TIMEOUT_MS - 1), str(MAX_TOOL_TIMEOUT_MS + 1)],
)
def test_bad_override_falls_back_instead_of_raising(
    raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stray environment value must not break tool registration.

    ``timeout_ms`` is resolved while building every ToolSpec, so raising here
    would take down the whole tool registry rather than one call.
    """
    monkeypatch.setenv("SB_TOOL_TIMEOUT_MS", raw)
    assert default_tool_timeout_ms() == DEFAULT_TOOL_TIMEOUT_MS


def test_tool_spec_picks_up_the_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """The override must reach ToolSpec, not just the helper."""
    from brain.kernel.contracts import SafetyClass, ToolSpec

    monkeypatch.setenv("SB_TOOL_TIMEOUT_MS", "7500")
    spec = ToolSpec(
        tool_id="test.budget",
        name="budget probe",
        description="probe",
        safety_class=SafetyClass.READ_ONLY,
    )
    assert spec.timeout_ms == 7_500


def test_explicit_timeout_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool that declares its own budget keeps it."""
    from brain.kernel.contracts import SafetyClass, ToolSpec

    monkeypatch.setenv("SB_TOOL_TIMEOUT_MS", "7500")
    spec = ToolSpec(
        tool_id="test.budget.explicit",
        name="budget probe",
        description="probe",
        safety_class=SafetyClass.READ_ONLY,
        timeout_ms=1_000,
    )
    assert spec.timeout_ms == 1_000
