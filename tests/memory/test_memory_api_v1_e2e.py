"""End-to-end Memory API v1 round-trip.

A single test that exercises the core public routes plus the knowledge
assimilation lifecycle in sequence to prove the Memory API works as a whole,
not just piece-by-piece. The per-route tests in
``tests/memory/test_memory_api_v1_routes.py`` already cover individual contracts;
this file is the integration proof.

What the test does, in order:

  1. ``POST /v1/memory/ingest``        — add a markdown chunk via raw text
  2. ``POST /v1/memory/recall``        — retrieve it; assert chunk_hash plumbing
  3. ``POST /v1/memory/pack``          — bounded pack with layered citations
  4. ``POST /v1/memory/assimilation/shravan``      — source-aware intake
  5. ``POST /v1/memory/assimilation/manan``        — reflection
  6. ``POST /v1/memory/assimilation/nididhyasan``  — practice loop
  7. ``GET  /v1/memory/assimilation/status``       — maturity status
  8. ``GET  /v1/memory/assimilation/review``       — review queue
  9. ``POST /v1/grounded/answer``      — citation_gate + trajectory_id present
 10. ``POST /v1/grounded/eval``        — nugget coverage + citation grading
 11. ``POST /v1/decisions``            — idempotent decision write
 12. ``GET  /v1/decisions``            — list contains what we just recorded
 13. ``GET  /v1/decisions/{ref}``      — single-record round-trip
 14. ``POST /v1/decisions/extract``    — markdown DECISION block parse
 15. ``POST /v1/meetings/extract``     — action items + citations
 16. ``GET  /v1/open_loops``           — vault TODOs with citations
 17. ``GET  /v1/audit/event_log``      — events tail

After all 17 calls, the test asserts the Memory API's brand-promise invariant:
**every Citation envelope returned across the run has a non-empty chunk_hash
and a parseable retrieved_at timestamp.**
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from brain.serve import create_serve_app

pytestmark = [pytest.mark.integration]


_TOKEN = "e2e-memory-api-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}
_HASH_RE = re.compile(r"^[a-zA-Z0-9_\-:]+$")


def _walk_citations(payload: Any, citations: list[dict[str, Any]]) -> None:
    """Recursively collect every dict whose shape looks like a Citation."""
    if isinstance(payload, dict):
        if "chunk_hash" in payload and "retrieved_at" in payload:
            citations.append(payload)
        for v in payload.values():
            _walk_citations(v, citations)
    elif isinstance(payload, list):
        for item in payload:
            _walk_citations(item, citations)


def _assert_envelope(citation: dict[str, Any], where: str) -> None:
    chunk_hash = citation.get("chunk_hash")
    assert chunk_hash, f"empty chunk_hash in {where}: {citation}"
    assert isinstance(chunk_hash, str), f"non-string chunk_hash in {where}"
    assert _HASH_RE.match(chunk_hash), f"malformed chunk_hash {chunk_hash!r} in {where}"

    retrieved_at = citation.get("retrieved_at")
    assert retrieved_at, f"empty retrieved_at in {where}"
    # ISO 8601 with Z suffix; let datetime parse a normalised form.
    datetime.fromisoformat(retrieved_at.replace("Z", "+00:00"))

    score = citation.get("score")
    if score is not None:
        assert 0.0 <= float(score) <= 1.0, (
            f"score {score} out of [0, 1] in {where} — Memory API envelope must "
            f"normalise; see _normalize_score in brain/serve/routers/memory_api_v1.py"
        )


def test_memory_api_v1_full_round_trip(test_env, tmp_path) -> None:
    """Core routes plus assimilation in sequence; brand promise holds."""
    _ = test_env
    app = create_serve_app(auth_token=_TOKEN, enforce_approvals=False)
    client = TestClient(app)

    all_citations: list[dict[str, Any]] = []
    route_status: dict[str, int] = {}

    # ─ 1. Ingest ──────────────────────────────────────────────────────────
    ingest_text = (
        "## Memory API v1 launch plan\n\n"
        "Acme plans to ship the SecondBrain Memory API by may 12. "
        "The migration uses Antahkarana for personalised search and the "
        "Phase 3 rollout begins next month.\n\n"
        "DECISION: Adopt Memory API v1 contract\n"
        "Rationale: Twelve public routes are sufficient for external adoption.\n"
    )
    r = client.post(
        "/v1/memory/ingest",
        json={"content": ingest_text, "source_ref": "e2e-launch-plan"},
        headers=_AUTH,
    )
    route_status["ingest"] = r.status_code
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["chunk_count"] >= 1
    assert body["source_ref"] == "e2e-launch-plan"

    # ─ 2. Recall ──────────────────────────────────────────────────────────
    r = client.post(
        "/v1/memory/recall",
        json={"query": "Memory API launch plan", "top_k": 5},
        headers=_AUTH,
    )
    route_status["recall"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    _walk_citations(body, all_citations)

    # ─ 3. Pack ────────────────────────────────────────────────────────────
    r = client.post("/v1/memory/pack", json={"intent": "ship Memory API v1"}, headers=_AUTH)
    route_status["pack"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert body["intent"] == "ship Memory API v1"
    for key in ("facts", "decisions", "open_loops", "items"):
        assert key in body, f"pack missing layer '{key}'"
    _walk_citations(body, all_citations)

    # ─ 4. Shravan assimilation ────────────────────────────────────────────
    r = client.post(
        "/v1/memory/assimilation/shravan",
        json={
            "content": "No raw capture should move directly into durable memory.",
            "source_type": "design_note",
            "source_title": "E2E knowledge assimilation note",
            "authority": "primary",
            "trust_score": 0.9,
            "relevance_score": 1.0,
        },
        headers=_AUTH,
    )
    route_status["assimilation_shravan"] = r.status_code
    assert r.status_code == 200, r.text
    body = r.json()
    shravan_id = body["record"]["shravan_id"]
    assert body["next_stage"] == "manan"
    _walk_citations(body, all_citations)

    # ─ 5. Manan assimilation ──────────────────────────────────────────────
    r = client.post(
        "/v1/memory/assimilation/manan",
        json={"shravan_id": shravan_id, "connections": ["Memory API memory policy"]},
        headers=_AUTH,
    )
    route_status["assimilation_manan"] = r.status_code
    assert r.status_code == 200, r.text
    body = r.json()
    manan_id = body["record"]["manan_id"]
    assert body["next_stage"] == "nididhyasan"
    _walk_citations(body, all_citations)

    # ─ 6. Nididhyasan assimilation ────────────────────────────────────────
    r = client.post(
        "/v1/memory/assimilation/nididhyasan",
        json={
            "manan_id": manan_id,
            "implementation_type": "rule",
            "title": "Review raw capture before durable memory promotion",
        },
        headers=_AUTH,
    )
    route_status["assimilation_nididhyasan"] = r.status_code
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["next_stage"] == "lived_memory"
    _walk_citations(body, all_citations)

    # ─ 7. Assimilation status ─────────────────────────────────────────────
    r = client.get("/v1/memory/assimilation/status?limit=5", headers=_AUTH)
    route_status["assimilation_status"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert body["counts"]["shravan"] >= 1
    _walk_citations(body, all_citations)

    # ─ 8. Assimilation review ─────────────────────────────────────────────
    r = client.get("/v1/memory/assimilation/review?weekly=true&limit=5", headers=_AUTH)
    route_status["assimilation_review"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert "suggested_commands" in body
    _walk_citations(body, all_citations)

    # ─ 9. Grounded answer ─────────────────────────────────────────────────
    r = client.post(
        "/v1/grounded/answer",
        json={"question": "what is the Memory API launch plan", "top_k": 3},
        headers=_AUTH,
    )
    route_status["grounded_answer"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert "answer" in body
    assert body["trajectory_id"].startswith("traj_")
    # citation_gate is always reported, even when it passed
    assert "citation_gate" in body
    _walk_citations(body, all_citations)

    # ─ 10. Grounded eval ──────────────────────────────────────────────────
    r = client.post(
        "/v1/grounded/eval",
        json={
            "agent_output": (
                "The Memory API ships by may 12 [chunk1] and uses Antahkarana "
                "for personalised search [chunk2]."
            ),
            "expected_nuggets": ["may 12", "antahkarana"],
            "citations_required": True,
        },
        headers=_AUTH,
    )
    route_status["grounded_eval"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert body["nugget_coverage"] == 1.0
    assert body["citation_grade"] == 1.0
    assert body["missing_nuggets"] == []

    # ─ 11. Decisions record ───────────────────────────────────────────────
    r = client.post(
        "/v1/decisions",
        json={
            "key": "memory_api.e2e.demo",
            "title": "End-to-end Memory API verification",
            "rationale": "Every memory-bearing response must carry a Citation envelope.",
            "alternatives": ["skip integration test"],
            "impacted_entities": ["memory_api", "v1"],
            "project": "memory_api",
        },
        headers={**_AUTH, "Idempotency-Key": "e2e-1"},
    )
    route_status["decisions_record"] = r.status_code
    assert r.status_code == 201
    record = r.json()
    decision_ref = record["decision_ref"]
    assert decision_ref.startswith("catalog:")
    _walk_citations(record, all_citations)

    # ─ 12. Decisions list ─────────────────────────────────────────────────
    r = client.get("/v1/decisions?limit=20", headers=_AUTH)
    route_status["decisions_list"] = r.status_code
    assert r.status_code == 200
    listing = r.json()
    assert any(d["decision_ref"] == decision_ref for d in listing["results"]), (
        "Just-recorded decision missing from list"
    )
    _walk_citations(listing, all_citations)

    # ─ 13. Decisions get ──────────────────────────────────────────────────
    r = client.get(f"/v1/decisions/{decision_ref}", headers=_AUTH)
    route_status["decisions_get"] = r.status_code
    assert r.status_code == 200
    fetched = r.json()
    assert fetched["title"] == "End-to-end Memory API verification"
    _walk_citations(fetched, all_citations)

    # ─ 14. Decisions extract ──────────────────────────────────────────────
    r = client.post(
        "/v1/decisions/extract",
        json={
            "text": (
                "# Project notes\n"
                "DECISION: Run end-to-end smoke test\n"
                "Rationale: Prove the Memory API works as a whole.\n"
            )
        },
        headers=_AUTH,
    )
    route_status["decisions_extract"] = r.status_code
    assert r.status_code == 200
    candidates = r.json()["candidates"]
    assert isinstance(candidates, list)

    # ─ 15. Meetings extract ───────────────────────────────────────────────
    r = client.post(
        "/v1/meetings/extract",
        json={
            "transcript": (
                "Alice: We need to ship the Memory API by may 12.\n"
                "Bob: I'll write the e2e test by friday.\n"
                "Alice: Risk — sentence-transformers cold start adds latency.\n"
            ),
            "title": "Memory API kickoff",
        },
        headers=_AUTH,
    )
    route_status["meetings_extract"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert body["title"] == "Memory API kickoff"
    assert "summary" in body
    _walk_citations(body, all_citations)

    # ─ 16. Open loops ─────────────────────────────────────────────────────
    r = client.get("/v1/open_loops", headers=_AUTH)
    route_status["open_loops"] = r.status_code
    assert r.status_code == 200
    _walk_citations(r.json(), all_citations)

    # ─ 17. Audit event log ────────────────────────────────────────────────
    r = client.get("/v1/audit/event_log?limit=20", headers=_AUTH)
    route_status["audit_event_log"] = r.status_code
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    assert isinstance(body["results"], list)

    # ─ Brand-promise invariant ────────────────────────────────────────────
    # Every Citation envelope produced anywhere across the 12 routes must
    # carry a well-formed chunk_hash, a parseable retrieved_at timestamp,
    # and a normalised score (when present).
    assert all_citations, (
        "no citations were collected across routes — Memory API is not carrying "
        "the brand promise; check the per-route handlers"
    )
    for i, cit in enumerate(all_citations):
        _assert_envelope(cit, where=f"citation #{i}")

    # ─ Final assertion: every route returned a 2xx ────────────────────────
    for name, code in route_status.items():
        assert 200 <= code < 300, f"route {name} returned {code}"
    assert len(route_status) == 17, (
        f"expected 17 routes exercised, got {len(route_status)}: {sorted(route_status.keys())}"
    )
