"""Tests for TravelAgent kernel integration."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from brain.travel.agent import TravelAgent


def test_travel_agent_run_query_creates_kernel_context():
    """TravelAgent.run_query creates RunContext and passes kernel_context to assistant."""
    with patch("brain.travel.agent.TravelPocketAssistant") as mock_cls:
        mock_assistant = MagicMock()
        mock_assistant.answer_query.return_value = {
            "intent": "flight_search",
            "summary": "test",
            "recommendations": [],
        }
        mock_cls.return_value = mock_assistant

        agent = TravelAgent("/tmp/test.db")
        result = agent.run_query(query="flights Delhi to Mumbai", session_id="sess1")

        mock_assistant.answer_query.assert_called_once()
        call_kw = mock_assistant.answer_query.call_args.kwargs
        assert "kernel_context" in call_kw
        kctx = call_kw["kernel_context"]
        assert "trace_id" in kctx
        assert "run_id" in kctx
        assert "session_id" in kctx
        assert result["_kernel"]["trace_id"] == kctx["trace_id"]
        assert result["_kernel"]["run_id"] == kctx["run_id"]


def test_travel_agent_run_cognitive_creates_kernel_context():
    """TravelAgent.run_cognitive creates RunContext and passes kernel_context."""
    with patch("brain.travel.agent.TravelPocketAssistant") as mock_cls:
        mock_assistant = MagicMock()
        mock_assistant.answer_cognitive.return_value = {
            "intent": "trip_plan",
            "summary": "test",
            "sub_agent_outputs": [],
        }
        mock_cls.return_value = mock_assistant

        agent = TravelAgent("/tmp/test.db")
        result = agent.run_cognitive(query="plan a trip to Goa", session_id="sess2")

        mock_assistant.answer_cognitive.assert_called_once()
        call_kw = mock_assistant.answer_cognitive.call_args.kwargs
        assert "kernel_context" in call_kw
        kctx = call_kw["kernel_context"]
        assert "trace_id" in kctx
        assert result["_kernel"]["trace_id"] == kctx["trace_id"]
