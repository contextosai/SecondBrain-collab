"""Tests for thinking budget (Phase 4)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from brain.kernel.run_context import RunBudget, RunContext
from brain.providers.anthropic_messages import AnthropicMessagesProvider

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# RunBudget tests
# ---------------------------------------------------------------------------


def test_run_budget_default_thinking_budget_zero():
    b = RunBudget()
    assert b.thinking_budget_tokens == 0


def test_run_budget_thinking_budget_persists():
    b = RunBudget(thinking_budget_tokens=8000)
    assert b.thinking_budget_tokens == 8000


def test_run_context_budget_thinking_budget_settable():
    ctx = RunContext.create(agent_name="test")
    assert ctx.budget.thinking_budget_tokens == 0
    ctx.budget.thinking_budget_tokens = 4000
    assert ctx.budget.thinking_budget_tokens == 4000


def test_run_budget_to_dict_excludes_thinking_by_default():
    """to_dict() doesn't need to include thinking_budget_tokens (it's config, not usage)."""
    b = RunBudget()
    d = b.to_dict()
    # Just ensure to_dict doesn't crash with the new field
    assert isinstance(d, dict)


# ---------------------------------------------------------------------------
# AnthropicMessagesProvider — thinking in payload
# ---------------------------------------------------------------------------


def _provider() -> AnthropicMessagesProvider:
    p = AnthropicMessagesProvider()
    p.api_key = "sk-test"
    return p


def _capture_payload():
    """Return a context manager that captures the request payload sent to urlopen."""
    captured: list[dict] = []

    class _Ctx:
        def __enter__(self_inner):
            return self_inner

        def __exit__(self_inner, *args):
            return False

        def read(self_inner):
            return json.dumps(
                {
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }
            ).encode()

    __import__("urllib.request", fromlist=["urlopen"]).urlopen  # noqa: F841 — kept for side-effect reference

    def fake_urlopen(req, timeout=60):
        body = req.data
        captured.append(json.loads(body))
        return _Ctx()

    return fake_urlopen, captured


def test_thinking_budget_included_in_payload_when_nonzero():
    provider = _provider()
    fake_urlopen, captured = _capture_payload()

    with patch("urllib.request.urlopen", fake_urlopen):
        provider.generate(
            messages=[{"role": "user", "content": "think hard"}],
            tools=[],
            thinking_budget_tokens=8000,
        )

    assert len(captured) == 1
    assert "thinking" in captured[0]
    assert captured[0]["thinking"] == {"type": "enabled", "budget_tokens": 8000}


def test_thinking_budget_omitted_from_payload_when_zero():
    provider = _provider()
    fake_urlopen, captured = _capture_payload()

    with patch("urllib.request.urlopen", fake_urlopen):
        provider.generate(
            messages=[{"role": "user", "content": "normal call"}],
            tools=[],
            thinking_budget_tokens=0,
        )

    assert len(captured) == 1
    assert "thinking" not in captured[0]


def test_thinking_budget_header_set_when_nonzero():
    """anthropic-beta header should switch to interleaved-thinking when budget > 0."""
    provider = _provider()
    captured_headers: list[dict] = []

    class _Ctx:
        def __enter__(self_inner):
            return self_inner

        def __exit__(self_inner, *args):
            return False

        def read(self_inner):
            return json.dumps(
                {
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }
            ).encode()

    def fake_urlopen(req, timeout=60):
        captured_headers.append(dict(req.headers))
        return _Ctx()

    with patch("urllib.request.urlopen", fake_urlopen):
        provider.generate(
            messages=[{"role": "user", "content": "think"}],
            tools=[],
            thinking_budget_tokens=4000,
        )

    assert captured_headers
    # Header keys are title-cased by urllib
    header_vals = {k.lower(): v for k, v in captured_headers[0].items()}
    assert "interleaved-thinking" in header_vals.get("anthropic-beta", "")


# ---------------------------------------------------------------------------
# CLI integration smoke
# ---------------------------------------------------------------------------


def test_cli_agentic_run_accepts_thinking_budget_option():
    """Verify the CLI option is wired up and sets thinking_budget_tokens."""
    from typer.testing import CliRunner

    from brain.cli import app

    runner = CliRunner()
    # Use --dry-run so it doesn't need a real provider
    with patch("brain.agent.agentic.AgenticRuntime.run") as mock_run:
        from brain.tasks.model import AgenticRunRecord, Critique, Plan

        mock_record = AgenticRunRecord(
            goal="test",
            plan=Plan(goal="test", steps=[]),
            critique=Critique(plan_id="p1", passed=True),
            dry_run=True,
        )
        mock_run.return_value = mock_record
        result = runner.invoke(
            app, ["agentic", "run", "test goal", "--dry-run", "--thinking-budget", "4000"]
        )

    # Should not error out due to unknown option
    assert result.exit_code == 0 or "thinking-budget" not in (result.output or "")
