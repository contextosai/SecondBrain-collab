"""Contract tests for Memory API v1 HTTP routes (`/v1/*`).

Asserts every route is reachable, returns the documented shape, and carries
the Citation envelope on memory-bearing responses. The fast path uses a
real ``create_serve_app`` instance with the ``test_env`` fixture so we hit
the actual router wiring.
"""

from __future__ import annotations
import pytest

from fastapi.testclient import TestClient

from brain.serve import create_serve_app

pytestmark = [pytest.mark.integration]


_TOKEN = "test-memory-api-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


def _client(test_env) -> TestClient:
    _ = test_env
    return TestClient(create_serve_app(auth_token=_TOKEN, enforce_approvals=False))


# ── Auth ────────────────────────────────────────────────────────────────────


def test_unauthenticated_request_rejected(test_env):
    client = _client(test_env)
    r = client.post("/v1/memory/recall", json={"query": "hi"})
    assert r.status_code == 401


# ── Memory ──────────────────────────────────────────────────────────────────


def test_memory_recall_returns_results_with_citation(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/memory/recall",
        json={"query": "secondbrain", "top_k": 3},
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    assert body["query"] == "secondbrain"
    # If there are any results, each must carry a Citation envelope
    for item in body["results"]:
        assert "content" in item
        assert "citation" in item
        cit = item["citation"]
        assert "chunk_hash" in cit and cit["chunk_hash"]
        assert "source_path" in cit
        assert "retrieved_at" in cit


def test_memory_ingest_text_returns_summary(test_env, tmp_path):
    client = _client(test_env)
    r = client.post(
        "/v1/memory/ingest",
        json={
            "content": "## Test note\nA paragraph of substantive prose for ingestion.",
            "source_ref": "test-note-1",
        },
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert "ingested_at" in body
    assert "chunk_count" in body
    assert body["source_ref"] == "test-note-1"


def test_memory_ingest_requires_path_or_content(test_env):
    client = _client(test_env)
    r = client.post("/v1/memory/ingest", json={}, headers=_AUTH)
    assert r.status_code == 400


def test_memory_forget_requires_source_path_or_chunk_hash(test_env):
    client = _client(test_env)
    r = client.post("/v1/memory/forget", json={}, headers=_AUTH)
    assert r.status_code == 400


def test_memory_forget_unauthenticated_rejected(test_env):
    client = _client(test_env)
    r = client.post("/v1/memory/forget", json={"source_path": "/v/x.md"})
    assert r.status_code == 401


def test_memory_forget_returns_envelope_when_nothing_matches(test_env):
    """Forget against a path that was never ingested still returns 200 with
    forgotten_count == 0 — the Memory API is idempotent on the forget path."""
    client = _client(test_env)
    r = client.post(
        "/v1/memory/forget",
        json={"source_path": "/never/ingested.md"},
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["forgotten_count"] == 0
    assert body["per_dimension"] == {"source_path": 0}
    assert body["source_path"] == "/never/ingested.md"
    assert body["chunk_hash"] is None
    assert "forgotten_at" in body


def test_memory_forget_accepts_chunk_hash_form(test_env):
    """Forget by chunk_hash returns the same envelope shape; a hash that
    doesn't exist returns count 0 (idempotent)."""
    client = _client(test_env)
    r = client.post(
        "/v1/memory/forget",
        json={"chunk_hash": "deadbeef00000000"},
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["forgotten_count"] == 0
    assert body["per_dimension"] == {"chunk_hash": 0}
    assert body["chunk_hash"] == "deadbeef00000000"
    assert body["source_path"] is None


def test_memory_forget_accepts_both_dimensions(test_env):
    """Forget can specify source_path AND chunk_hash in one call; the
    response reports per-dimension counts so audit can attribute precisely."""
    client = _client(test_env)
    r = client.post(
        "/v1/memory/forget",
        json={
            "source_path": "/v/never-ingested.md",
            "chunk_hash": "cafebabe00000000",
        },
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["forgotten_count"] == 0
    assert body["per_dimension"] == {"source_path": 0, "chunk_hash": 0}


def test_memory_pack_returns_layered_payload(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/memory/pack",
        json={"intent": "ship Memory API v1"},
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["intent"] == "ship Memory API v1"
    assert "facts" in body
    assert "decisions" in body
    assert "open_loops" in body
    assert "items" in body
    assert "item_count" in body


def test_memory_assimilation_lifecycle_routes_return_maturity_and_citations(test_env):
    client = _client(test_env)

    r = client.post(
        "/v1/memory/assimilation/shravan",
        json={
            "content": "No raw capture should go directly into durable memory.",
            "source_type": "design_note",
            "source_title": "Memory API assimilation test",
            "authority": "primary",
            "trust_score": 0.9,
            "relevance_score": 1.0,
        },
        headers=_AUTH,
    )
    assert r.status_code == 200, r.text
    shravan_body = r.json()
    shravan_id = shravan_body["record"]["shravan_id"]
    assert shravan_body["next_stage"] == "manan"
    assert shravan_body["knowledge_maturity"]["memory_type"] == "Heard Memory"
    assert shravan_body["citations"][0]["chunk_hash"]

    r = client.post(
        "/v1/memory/assimilation/manan",
        json={
            "shravan_id": shravan_id,
            "questions": ["What policy should enforce this?"],
            "connections": ["memory governance"],
        },
        headers=_AUTH,
    )
    assert r.status_code == 200, r.text
    manan_body = r.json()
    manan_id = manan_body["record"]["manan_id"]
    assert manan_body["next_stage"] == "nididhyasan"
    assert manan_body["knowledge_maturity"]["memory_type"] == "Reflected Memory"
    assert manan_body["citations"][0]["chunk_hash"]

    r = client.post(
        "/v1/memory/assimilation/nididhyasan",
        json={
            "manan_id": manan_id,
            "implementation_type": "rule",
            "title": "Do not promote raw capture directly to durable memory",
            "propose_memory": True,
        },
        headers=_AUTH,
    )
    assert r.status_code == 200, r.text
    nididhyasan_body = r.json()
    assert nididhyasan_body["next_stage"] == "lived_memory"
    assert nididhyasan_body["knowledge_maturity"]["nididhyasan_score"] > 0
    assert nididhyasan_body["citations"][0]["chunk_hash"]
    assert nididhyasan_body["memory_review_proposal"]["status"] == "pending_review"

    r = client.get("/v1/memory/assimilation/status?limit=5", headers=_AUTH)
    assert r.status_code == 200
    status_body = r.json()
    assert status_body["counts"]["shravan"] >= 1
    assert status_body["recent"][0]["citation"]["chunk_hash"]

    r = client.get("/v1/memory/assimilation/review?weekly=true&limit=5", headers=_AUTH)
    assert r.status_code == 200
    review_body = r.json()
    assert review_body["weekly"] is True
    assert "suggested_commands" in review_body


# ── Grounded ────────────────────────────────────────────────────────────────


def test_grounded_answer_returns_envelope(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/grounded/answer",
        json={"question": "what is secondbrain", "top_k": 3},
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert "answer" in body
    assert "citations" in body
    assert "trajectory_id" in body
    assert body["trajectory_id"].startswith("traj_")
    # citation_gate must always be reported even if it passed
    assert "citation_gate" in body


def test_grounded_eval_scores_nuggets_and_citations(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/grounded/eval",
        json={
            "agent_output": "The migration plan begins on may 12 [c1].",
            "expected_nuggets": ["migration", "may 12"],
            "citations_required": True,
        },
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["nugget_coverage"] == 1.0  # both nuggets present
    assert body["citation_grade"] == 1.0  # at least one [chunk_id]
    assert body["missing_nuggets"] == []


def test_grounded_eval_flags_missing_citations(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/grounded/eval",
        json={
            "agent_output": "Plain answer without citations.",
            "expected_nuggets": ["plain"],
            "citations_required": True,
        },
        headers=_AUTH,
    )
    body = r.json()
    assert body["citation_grade"] == 0.0
    assert any("inline citations" in c for c in body["unsupported_claims"])


# ── Decisions ───────────────────────────────────────────────────────────────


def test_decisions_record_then_get(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/decisions",
        json={
            "key": "memory_api.test.demo",
            "title": "Demo decision",
            "rationale": "Memory API v1 contract test.",
            "alternatives": ["do nothing"],
            "impacted_entities": ["memory_api"],
            "project": "memory_api",
        },
        headers={**_AUTH, "Idempotency-Key": "demo-1"},
    )
    assert r.status_code == 201
    record = r.json()
    assert record["title"] == "Demo decision"
    assert record["rationale"] == "Memory API v1 contract test."
    assert record["citation"]["chunk_hash"]
    assert record["decision_ref"].startswith("catalog:")

    # Round-trip via GET
    ref = record["decision_ref"]
    g = client.get(f"/v1/decisions/{ref}", headers=_AUTH)
    assert g.status_code == 200
    assert g.json()["title"] == "Demo decision"


def test_decisions_record_requires_idempotency_key(test_env):
    client = _client(test_env)
    r = client.post(
        "/v1/decisions",
        json={
            "key": "memory_api.test.no_key",
            "title": "No key",
            "rationale": "x",
        },
        headers=_AUTH,
    )
    assert r.status_code == 400


def test_decisions_list_returns_results_array(test_env):
    client = _client(test_env)
    r = client.get("/v1/decisions?limit=10", headers=_AUTH)
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    assert isinstance(body["results"], list)


def test_decisions_extract_returns_candidates(test_env):
    client = _client(test_env)
    text = "# Decisions\nDECISION: Adopt Memory API v1 contract\nRationale: Ship the front door.\n"
    r = client.post("/v1/decisions/extract", json={"text": text}, headers=_AUTH)
    assert r.status_code == 200
    body = r.json()
    assert "candidates" in body
    assert isinstance(body["candidates"], list)


# ── Meetings ────────────────────────────────────────────────────────────────


def test_meetings_extract_returns_action_items_with_citations(test_env):
    client = _client(test_env)
    transcript = (
        "Alice: We need to ship the Memory API by may 12.\n"
        "Bob: I'll write the contract test by friday.\n"
    )
    r = client.post(
        "/v1/meetings/extract",
        json={"transcript": transcript, "title": "Memory API kickoff"},
        headers=_AUTH,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "Memory API kickoff"
    assert "summary" in body
    assert "action_items" in body
    # Every action item carries a citation
    for ai in body["action_items"]:
        assert "citation" in ai
        assert ai["citation"]["chunk_hash"]


# ── Open loops ──────────────────────────────────────────────────────────────


def test_open_loops_returns_results_with_citations(test_env):
    client = _client(test_env)
    r = client.get("/v1/open_loops", headers=_AUTH)
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    for item in body["results"]:
        assert "citation" in item
        assert item["citation"]["chunk_hash"]


# ── Audit ───────────────────────────────────────────────────────────────────


def test_audit_event_log_returns_results_array(test_env):
    client = _client(test_env)
    r = client.get("/v1/audit/event_log?limit=10", headers=_AUTH)
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    assert isinstance(body["results"], list)
