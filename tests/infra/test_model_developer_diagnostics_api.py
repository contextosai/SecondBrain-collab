from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from brain.agent_runtime.policy import PermissionPolicy
from brain.context_budget_hints import normalize_source_key, save_context_budget_rank_hints
from brain.db.topology import StateDatabase, resolve_db_path
from brain.institutional import MemoryWriteItem, MemoryWriteProposal
from brain.memory import MemoryReviewQueueStore
from brain.obs import RuntimeObservationStore
from brain.serve import create_serve_app
from brain.state import run_migrations
from brain.state.db import get_connection

pytestmark = [pytest.mark.integration]


def _auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def test_model_developer_diagnostics_routes(test_env, monkeypatch) -> None:
    _ = test_env
    monkeypatch.setattr(
        "brain.serve.routers.diagnostics.vector_store",
        lambda _settings: SimpleNamespace(
            count=lambda: 7,
            count_by_path=lambda _path: 1,
        ),
    )
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    client = TestClient(app)
    settings = app.state.settings
    run_migrations(settings.paths.db_path)
    with get_connection(resolve_db_path(settings.paths.db_path, StateDatabase.KNOWLEDGE)) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO context_items (
                id, type, title, body, metadata_json, layer, source_uri, hash, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,  # noqa: E501
            (
                "diag_context_item",
                "memory",
                "Diagnostics source",
                "Large context body " * 120,
                json.dumps(
                    {
                        "score": 0.1,
                        "why_included": "diagnostics test fixture",
                    }
                ),
                "MEMORY",
                str(settings.paths.vault / "diagnostics-source.md"),
                "diag_hash",
                "2026-04-28T00:00:00Z",
                "2026-04-28T00:00:00Z",
            ),
        )

    PermissionPolicy(settings.paths.db_path, approval_mode="safe").create_approval_request(
        session_id="diag_session",
        agent_id="diag_agent",
        tool_name="run_command",
        person_id="operator",
        payload={
            "argv": ["touch", "note.txt"],
            "pattern": "cmdsha:diag",
            "reason": "write requires approval",
            "subject": "Command",
        },
    )
    RuntimeObservationStore(settings.paths.db_path).emit_event(
        surface="chat_repl",
        event_type="turn.fallback",
        session_id="diag_session",
        turn_id="turn_1",
        provider="openai",
        model="gpt-5-mini",
        payload={
            "requested_provider": "openai",
            "requested_model": "gpt-5-mini",
            "responding_provider": "local",
            "responding_model": "local-echo",
            "provider_failures": [{"provider": "openai", "reason": "missing key"}],
        },
        metrics={"cost_usd": 0.0},
    )
    MemoryReviewQueueStore(settings.paths.db_path, event_log=app.state.services.event_log).enqueue(
        MemoryWriteProposal(
            task_id="diag_memory",
            items=[
                MemoryWriteItem(
                    statement="Diagnostics expose provenance before durable memory writes.",
                    memory_type="semantic",
                    confidence=0.8,
                    provenance=["trace:diag_trace", "evidence:diag_ev"],
                )
            ],
        ),
        source_trace_id="diag_trace",
        source_run_id="diag_session",
        surface="test",
    )

    aggregate = client.get("/diagnostics/model-developer", headers=_auth_headers())
    assert aggregate.status_code == 200
    payload = aggregate.json()
    assert payload["context_doctor"]["vector_index"]["count"] == 7
    assert "used_tokens_estimate" in payload["context_doctor"]["context_budget"]
    assert (
        payload["context_doctor"]["context_budget"]["top_token_consuming_sources"][0]["title"]
        == "Diagnostics source"
    )
    assert "rank_hints" in payload["context_doctor"]
    assert payload["providers"]["matrix"]
    assert any(row["actual_provider"] == "local" for row in payload["providers"]["routes"])
    assert payload["approvals_ledger"]["count"] >= 1
    assert payload["memory_review_summary"]["pending_count"] >= 1

    ledger = client.get("/approvals/ledger", headers=_auth_headers())
    assert ledger.status_code == 200
    assert any(row["action_pattern"] == "cmdsha:diag" for row in ledger.json()["approvals"])

    policy = client.post(
        "/diagnostics/policy/simulate",
        headers=_auth_headers(),
        json={"command": "rm -rf out", "approval_mode": "safe", "persist": False},
    )
    assert policy.status_code == 200
    assert policy.json()["policy_simulation"]["decision"] == "denied"

    write_hints = client.post(
        "/diagnostics/context/rank-hints/write",
        headers=_auth_headers(),
        json={},
    )
    assert write_hints.status_code == 200
    write_payload = write_hints.json()
    assert write_payload["rank_hints_written"] is True
    assert (settings.paths.state_dir / "context_budget" / "rank_hints.json").is_file()

    obsolete_path = settings.paths.vault / "obsolete-context.md"
    save_context_budget_rank_hints(
        {
            "schema_version": "1.0",
            "hint_count": 1,
            "hints": [
                {
                    "source": str(obsolete_path),
                    "source_key": normalize_source_key(str(obsolete_path)),
                    "action": "penalize",
                    "weight": 0.35,
                    "reason": "low-value context item from context doctor",
                    "metadata": {"managed_by": "context_doctor"},
                }
            ],
        },
        state_dir=settings.paths.state_dir,
    )
    cleanup_preview = client.post(
        "/diagnostics/context/rank-hints/cleanup",
        headers=_auth_headers(),
        json={"apply": False},
    )
    assert cleanup_preview.status_code == 200
    assert cleanup_preview.json()["rank_hints_cleanup"]["mode"] == "dry_run"
    cleanup_apply = client.post(
        "/diagnostics/context/rank-hints/cleanup",
        headers=_auth_headers(),
        json={"apply": True},
    )
    assert cleanup_apply.status_code == 200
    cleanup_payload = cleanup_apply.json()["rank_hints_cleanup"]
    assert cleanup_payload["mode"] == "applied"
    assert cleanup_payload["writes"]
