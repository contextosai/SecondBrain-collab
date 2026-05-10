"""CLI tests for `sb traces tool-calls` inspection."""

from __future__ import annotations
import pytest

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_traces_tool_calls_filters_by_trace_and_tool(test_env) -> None:
    _ = test_env
    settings = get_settings()
    event_log = EventLog(settings.paths.db_path)
    event_log.log_chat_session("sess_tc_1", "local", "local", "off")
    event_log.log_tool_call(
        session_id="sess_tc_1",
        tool_name="open_loops",
        tool_args_json="{}",
        tool_result_json='{"ok":true}',
        status="ok",
        latency_ms=1,
        trace_id="sess_tc_1:call1",
        metadata={"status": "ok"},
    )
    event_log.log_tool_call(
        session_id="sess_tc_1",
        tool_name="local_search",
        tool_args_json='{"query":"hello"}',
        tool_result_json='{"ok":true}',
        status="ok",
        latency_ms=2,
        trace_id="sess_tc_1:call2",
        metadata={"status": "ok"},
    )

    result = runner.invoke(
        app,
        [
            "traces",
            "tool-calls",
            "--session-id",
            "sess_tc_1",
            "--tool-name",
            "open_loops",
            "--trace-id",
            "sess_tc_1:call1",
            "--json",
        ],
    )
    assert result.exit_code == 0
    assert "open_loops" in result.stdout
    assert "sess_tc_1:call1" in result.stdout
    assert "local_search" not in result.stdout
