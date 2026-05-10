"""Unit tests for meeting multi-agent orchestration."""

from __future__ import annotations

from brain.decisions.meeting_agents import MeetingAgentOrchestrator


def test_meeting_agent_orchestrator_returns_all_role_reports() -> None:
    transcript = """
# Sync

Decisions:
- Decision: Keep pilot small because support bandwidth is limited

Actions:
- Action: @alice to send pilot timeline due: 2026-02-20
- Action: @bob to draft onboarding email
"""
    result = MeetingAgentOrchestrator().run(transcript_text=transcript)

    report_ids = [report.agent_id for report in result.reports]
    assert report_ids == ["extractor", "verifier", "planner", "notifier"]
    assert len(result.extraction.decisions) == 1
    assert len(result.extraction.actions) == 2
    assert "alice" in result.actions_by_owner
