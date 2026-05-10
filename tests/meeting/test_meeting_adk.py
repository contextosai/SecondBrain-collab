"""Tests for ADK meeting orchestration helpers."""

from __future__ import annotations

from brain.decisions.meeting_adk import adk_runtime_available, load_meeting_adk_prompt_pack
from brain.prompts import PromptStore


def test_adk_runtime_available_requires_google_api_key(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ok, reason = adk_runtime_available()
    assert ok is False
    assert reason is not None
    assert "GOOGLE_API_KEY" in reason
    assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in reason


def test_adk_runtime_available_accepts_legacy_gemini_api_key(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "legacy-key")
    ok, reason = adk_runtime_available()
    assert ok is True or (reason is not None and "ADK runtime unavailable" in reason)


def test_load_meeting_adk_prompt_pack_from_store_override(tmp_path) -> None:
    overrides_dir = tmp_path / "_prompts"
    overrides_dir.mkdir(parents=True, exist_ok=True)
    (overrides_dir / "prompts.yaml").write_text(
        """
prompts:
  meeting.adk.planner.instruction:
    version: "9.9.9"
    text: "Planner override prompt for tests."
""".strip(),
        encoding="utf-8",
    )

    prompt_pack = load_meeting_adk_prompt_pack(PromptStore(overrides_dir=overrides_dir))
    assert prompt_pack.planner_instruction.text == "Planner override prompt for tests."
    assert prompt_pack.planner_instruction.version == "9.9.9"
