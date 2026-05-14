from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from brain.autotune.schemas import BenchmarkCandidate
from brain.autotune.store import AutotuneStore
from brain.config import get_settings
from brain.eval import EvalStore
from brain.obs import DecisionTraceStore
from brain.serve import create_serve_app
from brain.state import EventLog

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def test_quality_api_endpoints(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    settings = get_settings()
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_api_quality",
        task_graph_id="task_api_quality",
        goal="Inspect quality route",
        status="completed",
        started_at="2026-04-09T00:00:00+00:00",
        ended_at="2026-04-09T00:00:01+00:00",
        latency_ms=100,
        session_id="quality-api-session",
    )
    event_log = EventLog(settings.paths.db_path)
    event_log.log_event(
        event_type="eval.response_faithfulness",
        actor="eval",
        session_id="quality-api-session",
        outputs={"score": 0.9, "label": "faithful"},
        trace_id=trace_id,
    )

    store = EvalStore(settings.paths.db_path)
    eval_run_id = store.start_run(suite="goldens")
    store.record_case(
        eval_run_id=eval_run_id,
        case_id="golden_case",
        status="passed",
        expected={"ok": True},
        actual={"ok": True},
        metrics={"rowset_ok": True},
        reason="ok",
    )
    store.finish_run(
        eval_run_id=eval_run_id, status="passed", summary={"total": 1, "passed": 1, "failed": 0}
    )

    summary = client.get("/quality/summary", headers=_auth_headers())
    assert summary.status_code == 200
    assert "latest_gate" in summary.json()

    runs = client.get("/quality/runs", headers=_auth_headers())
    assert runs.status_code == 200
    rows = runs.json()["runs"]
    assert rows
    quality_run_id = rows[0]["quality_run_id"]

    detail = client.get(f"/quality/runs/{quality_run_id}", headers=_auth_headers())
    assert detail.status_code == 200
    assert "summary" in detail.json()

    suites = client.get("/quality/suites", headers=_auth_headers())
    assert suites.status_code == 200
    assert suites.json()["suites"]

    gate = client.get("/quality/gates/latest", headers=_auth_headers())
    assert gate.status_code == 200
    assert gate.json()["gate"] in {"ALLOW", "DEGRADE", "HITL", "BLOCK"}


def test_quality_api_promotes_replay_cases(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    settings = get_settings()
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_store.record(
        request_id="req_api_quality_replay",
        task_graph_id="task_api_quality_replay",
        goal="Replay through API",
        status="failed",
        started_at="2026-04-09T00:00:00+00:00",
        ended_at="2026-04-09T00:00:01+00:00",
        latency_ms=120,
        session_id="quality-api-replay-session",
        metadata={"route": "repl_prompt"},
    )

    replay = client.get("/quality/replay-cases", headers=_auth_headers())
    assert replay.status_code == 200
    case_id = replay.json()["replay_cases"][0]["case_id"]

    promoted = client.post(
        f"/quality/replay-cases/{case_id}/promote",
        headers=_auth_headers(),
    )
    assert promoted.status_code == 200
    assert promoted.json()["status"] == "promoted"
    assert promoted.json()["target_suite"] == "internal_replay:repl_prompt"

    replayed = client.post(
        f"/quality/replay-cases/{case_id}/run",
        headers=_auth_headers(),
    )
    assert replayed.status_code == 200
    assert replayed.json()["status"] == "failed"
    assert replayed.json()["result"]["adapter"] == "decision_trace"
    assert replayed.json()["result"]["runnable"] is True

    results = client.get("/quality/replay-results", headers=_auth_headers())
    assert results.status_code == 200
    assert any(row["replay_case_id"] == case_id for row in results.json()["replay_results"])


def test_quality_api_creates_replay_case_and_lists_evidence_links(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    settings = get_settings()
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_id = trace_store.record(
        request_id="req_api_quality_replay_create",
        task_graph_id="task_api_quality_replay_create",
        goal="Replay create through API",
        status="failed",
        started_at="2026-04-09T00:00:00+00:00",
        ended_at="2026-04-09T00:00:01+00:00",
        latency_ms=120,
        session_id="quality-api-replay-create-session",
        metadata={"route": "repl_prompt"},
    )

    created = client.post(
        "/quality/replay-create",
        headers=_auth_headers(),
        json={"trace_id": trace_id, "notes": "API replay create"},
    )

    assert created.status_code == 200
    payload = created.json()
    assert payload["status"] == "created"
    assert payload["evidence_link"]["trace_id"] == trace_id

    links = client.get("/quality/replay-evidence-links", headers=_auth_headers())
    assert links.status_code == 200
    assert any(row["trace_id"] == trace_id for row in links.json()["evidence_links"])


def test_quality_api_exposes_self_improvement_operator_state(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    settings = get_settings()
    store = AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )
    store.save_self_improvement_cycle(
        {
            "cycle_id": "cycle_api",
            "status": "partial",
            "dry_run": False,
            "runs_executed": [],
            "targets": [],
            "metadata": {"pressure_before": {"candidate_ids": ["bc-api"]}},
        }
    )
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-api",
            lane="repl_prompt",
            source="api-test",
            source_type="quality_replay_case",
            source_ref="replay-api",
            query="answer from local context",
            status="promoted",
            resolution_status="open",
            expected_properties=["complete_answer"],
        )
    )

    cycle = client.get("/autotune/cycles/cycle_api", headers=_auth_headers())
    assert cycle.status_code == 200
    assert cycle.json()["cycle_id"] == "cycle_api"

    unresolved = client.get(
        "/autotune/benchmark/unresolved?lane=repl_prompt",
        headers=_auth_headers(),
    )
    assert unresolved.status_code == 200
    assert any(row["candidate_id"] == "bc-api" for row in unresolved.json()["candidates"])
