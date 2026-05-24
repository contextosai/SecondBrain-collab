from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from brain.cli import app
from brain.company_brain import (
    CompanyBrainEvidenceReceipt,
    CompanyBrainKnowledgeAtom,
    CompanyBrainSearchHit,
    default_company_brain_db_path,
    review_company_brain_hits,
)

runner = CliRunner()


def _write_company_notes(root: Path) -> Path:
    notes = root / "ops.md"
    notes.write_text(
        """# Support Refund Process
Owner: Support Ops

- Verify the order status.
- If refund value is over $500, get manager approval.
- Record the refund in the ledger.

# Security Policy
All production exports must be approved before sharing customer data.
Never paste secrets into external tools.

DECISION: Refunds over $500 require manager approval
Rationale: Finance wants an audit trail.

OPENLOOP: Define the customer refund SLA.
""",
        encoding="utf-8",
    )
    return notes


def _store_company_brain(test_env, tmp_path: Path) -> Path:
    _write_company_notes(tmp_path)
    result = runner.invoke(
        app,
        [
            "company-brain",
            "db",
            "store",
            str(tmp_path),
            "--company",
            "Acme",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    db_path = default_company_brain_db_path(test_env["state"])
    assert db_path.exists()
    return db_path


def test_company_brain_search_reads_standalone_db_with_evidence(test_env, tmp_path: Path) -> None:
    db_path = _store_company_brain(test_env, tmp_path)

    result = runner.invoke(
        app,
        [
            "company-brain",
            "search",
            "refund approval",
            "--limit",
            "3",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "secondbrain.company_brain.search.v1"
    assert payload["db_path"] == str(db_path)
    assert payload["query"] == "refund approval"
    assert 1 <= len(payload["results"]) <= 3
    assert any("refund" in item["title"].lower() for item in payload["results"])
    assert all(0.0 <= item["score"] <= 1.0 for item in payload["results"])
    assert all(item["evidence"] for item in payload["results"])
    assert payload["review"]["approved"] is True
    assert payload["review"]["evidence_count"] >= 1
    assert not (test_env["state"] / "runtime.db").exists()
    assert not (test_env["state"] / "knowledge.db").exists()


def test_company_brain_query_returns_grounded_answer_from_standalone_db(
    test_env,
    tmp_path: Path,
) -> None:
    db_path = _store_company_brain(test_env, tmp_path)

    result = runner.invoke(
        app,
        [
            "company-brain",
            "query",
            "When do refunds require approval?",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "secondbrain.company_brain.query.v1"
    assert payload["db_path"] == str(db_path)
    assert payload["query"] == "When do refunds require approval?"
    assert "approval" in payload["answer"].lower()
    assert payload["evidence"]
    assert payload["review"]["approved"] is True
    assert "Decision:" in payload["review"]["decision_memo"]
    assert all(item["source_path"].endswith("ops.md") for item in payload["evidence"])


def test_company_brain_context_builds_task_pack_from_standalone_db(
    test_env,
    tmp_path: Path,
) -> None:
    db_path = _store_company_brain(test_env, tmp_path)

    result = runner.invoke(
        app,
        [
            "company-brain",
            "context",
            "support agent handling refund escalation",
            "--role",
            "support",
            "--limit",
            "4",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "secondbrain.company_brain.context.v1"
    assert payload["db_path"] == str(db_path)
    assert payload["task"] == "support agent handling refund escalation"
    assert payload["role"] == "support"
    assert "refund" in payload["context"].lower()
    assert payload["evidence"]
    assert payload["review"]["approved"] is True
    assert payload["context_pack"]["policy_controls"]["evidence_review"]["approved"] is True
    assert len(payload["items"]) <= 4


def test_company_brain_review_detects_buddhi_numeric_contradiction() -> None:
    hits = [
        CompanyBrainSearchHit(
            atom=CompanyBrainKnowledgeAtom(
                atom_id="atom_a",
                kind="policy",
                title="Refund approval limit",
                statement="Refund approval is required over $500.",
            ),
            score=0.9,
            evidence_receipts=[
                CompanyBrainEvidenceReceipt(
                    receipt_id="ev_a",
                    source_path="ops-a.md",
                    excerpt="Refund approval is required over $500.",
                )
            ],
        ),
        CompanyBrainSearchHit(
            atom=CompanyBrainKnowledgeAtom(
                atom_id="atom_b",
                kind="policy",
                title="Refund approval limit",
                statement="Refund approval is required over $750.",
            ),
            score=0.9,
            evidence_receipts=[
                CompanyBrainEvidenceReceipt(
                    receipt_id="ev_b",
                    source_path="ops-b.md",
                    excerpt="Refund approval is required over $750.",
                )
            ],
        ),
    ]

    review = review_company_brain_hits("refund approval limit", hits)

    assert review.approved is False
    assert review.concerns == ["contradictions_detected"]
    assert review.contradictions[0]["kind"] == "factual"
    assert "contradictions in evidence" in review.decision_memo
