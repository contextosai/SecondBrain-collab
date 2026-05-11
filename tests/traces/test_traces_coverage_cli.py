"""CLI tests for `sb traces coverage` trace-id coverage diagnostics."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_traces_coverage_reports_event_and_tool_trace_stats(test_env) -> None:
    _ = test_env
    settings = get_settings()
    event_log = EventLog(settings.paths.db_path)
    event_log.log_event(
        event_type="coverage.with_trace",
        actor="agent",
        status="completed",
        trace_id="trace_cov_1",
    )
    event_log.log_event(
        event_type="coverage.without_trace",
        actor="agent",
        status="completed",
    )
    event_log.log_chat_session("sess_cov_1", "local", "local", "off")
    event_log.log_tool_call(
        session_id="sess_cov_1",
        tool_name="open_loops",
        tool_args_json="{}",
        tool_result_json='{"ok": true}',
        status="ok",
        latency_ms=1,
        trace_id="trace_cov_1",
    )
    event_log.log_tool_call(
        session_id="sess_cov_1",
        tool_name="open_loops",
        tool_args_json="{}",
        tool_result_json='{"ok": true}',
        status="ok",
        latency_ms=1,
    )

    result = runner.invoke(app, ["traces", "coverage", "--json"])
    assert result.exit_code == 0
    assert '"events"' in result.stdout
    assert '"tool_calls"' in result.stdout
    assert '"with_trace_id"' in result.stdout
    assert '"without_trace_id"' in result.stdout
