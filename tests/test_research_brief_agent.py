"""Tests for ``brain.agents.research_brief`` — end-to-end agent on the SDK."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from brain.agent_sdk import SecondBrainRunResult
from brain.agents.research_brief import ResearchBriefAgent, build_contract
from brain.harness import KillSwitch, Rollout, RolloutStage


def _fake_run_result(
    text: str = "Summary covers summary and citations.\n[vault:topic]",
) -> SecondBrainRunResult:
    return SecondBrainRunResult(
        text=text,
        session_id="sess-1",
        cost_usd=0.02,
        input_tokens=42,
        output_tokens=84,
        duration_s=2.3,
        stop_reason="end_turn",
        raw_messages=[],
    )


def test_build_contract_is_valid():
    c = build_contract()
    assert c.intent == "support.research.brief"
    assert c.approval_tier == "gate"
    assert "WebFetch" in c.tool_allowlist


def test_agent_routes_to_baseline_when_kill_switch_open(tmp_path: Path):
    ks = KillSwitch(path=tmp_path / "kill")
    ks.trip("test")
    agent = ResearchBriefAgent(
        rollout=Rollout(
            intent="support.research.brief",
            stage=RolloutStage.FULL,
            kill_switch=ks,
        )
    )
    result = agent.run("agent harness patterns")
    assert result.routed_to_new_agent is False
    assert result.decision is None
    assert result.report is None
    assert "kill switch" in result.baseline_text.lower()
    assert result.manifest.content_hash()


def test_agent_full_pipeline_with_patched_runner(tmp_path: Path):
    agent = ResearchBriefAgent(
        rollout=Rollout(
            intent="support.research.brief",
            stage=RolloutStage.FULL,
            kill_switch=KillSwitch(path=tmp_path / "no-kill"),
        ),
    )
    with patch.object(agent._runner, "run_sync", return_value=_fake_run_result()):
        result = agent.run("contextos harness")

    assert result.routed_to_new_agent is True
    assert result.run_result is not None
    assert result.decision is not None
    assert result.decision.decision_key == "support.research.brief"
    assert result.decision.budget_usage["cost_usd"] == pytest.approx(0.02)
    # Manifest reference is appended automatically.
    pack_refs = [r for r in result.decision.evidence_refs if r.startswith("pack:")]
    assert pack_refs and pack_refs[0].endswith("@1.0.0")
    # Five evaluators ran.
    names = {v.evaluator for v in result.report.verdicts}
    assert names == {"policy", "utility", "latency", "safety", "economics"}
    assert result.report.ok


def test_agent_manifest_is_deterministic_for_topic():
    agent = ResearchBriefAgent()
    a = agent._manifest_for_topic("ContextOS Harness")
    b = agent._manifest_for_topic("contextos  harness ")
    assert a.content_hash() == b.content_hash()


def test_agent_rejects_empty_topic():
    agent = ResearchBriefAgent()
    with pytest.raises(ValueError):
        agent.run("   ")
