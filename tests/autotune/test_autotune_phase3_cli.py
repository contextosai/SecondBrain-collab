from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict[str, object] | list[object]:
    return json.loads(stdout.strip())


def test_benchmark_ingest_from_repl_and_show_cli(test_env) -> None:
    settings = get_settings()
    event_log = EventLog(settings.paths.db_path)
    event_log.log_chat_session(
        "phase3-cli-1", provider="openai", model="test", web_mode="off", title="phase3"
    )
    event_log.log_chat_message("phase3-cli-1", "user", "Can you summarize ingestion policy for me?")
    event_log.log_tool_call(
        session_id="phase3-cli-1",
        tool_name="ingest_path",
        tool_args_json='{"path":"/tmp/example.txt"}',
        tool_result_json='{"error":"Write confirmation required"}',
        status="error",
        latency_ms=5,
        trace_id="phase3-cli-1:t1",
        metadata={"status": "error", "error": "Write confirmation required"},
    )
    event_log.log_chat_message(
        "phase3-cli-1", "assistant", "I attempted ingestion even though it was not requested."
    )

    ingest = runner.invoke(
        app,
        [
            "autotune",
            "benchmark",
            "ingest-from-repl",
            "repl_prompt",
            "--session-id",
            "phase3-cli-1",
            "--json",
        ],
    )
    assert ingest.exit_code == 0
    candidates = _payload(ingest.stdout)
    assert isinstance(candidates, list)
    assert candidates
    candidate_id = str(candidates[0]["candidate_id"])

    shown = runner.invoke(app, ["autotune", "benchmark", "show", candidate_id, "--json"])
    assert shown.exit_code == 0
    payload = _payload(shown.stdout)
    assert isinstance(payload, dict)
    assert payload["source_type"] == "repl_transcript"
    assert payload["failure_type"] == "unnecessary_tooling"


def test_autotune_health_and_status_include_phase3_fields(test_env) -> None:
    health = runner.invoke(app, ["autotune", "health", "--json"])
    assert health.exit_code == 0
    health_payload = _payload(health.stdout)
    assert isinstance(health_payload, list)
    if health_payload:
        assert "benchmark_sources" in health_payload[0]
        assert "confirmation" in health_payload[0]

    status = runner.invoke(app, ["autotune", "status", "--json"])
    assert status.exit_code == 0
    status_payload = _payload(status.stdout)
    assert isinstance(status_payload, dict)
    assert "lane_summaries" in status_payload
