"""Tests for MarketerAgent kernel integration."""

from __future__ import annotations

from unittest.mock import patch

from brain.marketing.agent import MarketerAgent


def test_marketer_agent_run_passes_lineage():
    """MarketerAgent.run creates RunContext and passes lineage_override to run_marketer."""
    with patch("brain.marketing.agent.run_marketer") as mock_run:
        mock_run.return_value = type(
            "Result",
            (),
            {
                "run_id": "run_abc",
                "campaign_id": "cmp_xyz",
                "mode": "plan",
                "dry_run": True,
                "artifacts": type("Artifacts", (), {"guardrails_pass": True})(),
                "run_dir": "/tmp",
                "duration_ms": 100,
                "error": None,
            },
        )()

        agent = MarketerAgent()
        agent.run("Promote summer sale 20% off", dry_run=True, session_id="sess1")

        mock_run.assert_called_once()
        call_kw = mock_run.call_args.kwargs
        assert "lineage_override" in call_kw
        lineage = call_kw["lineage_override"]
        assert "trace_id" in lineage
        assert "run_id" in lineage
        assert "session_id" in lineage
