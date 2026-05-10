"""Proof obligation checks."""

from __future__ import annotations

from brain.policies import ProofObligation, check_proof_obligations


def test_check_proof_obligations_reports_missing_refs() -> None:
    obligations = [
        ProofObligation(
            po_id="PO_EXEC_RETURN_PROOF",
            when={"action": "create_return_authorization"},
            must_attach=("tool_transcript_ref", "return_authorization_ref"),
        ),
    ]

    result = check_proof_obligations(
        obligations,
        context={"action": "create_return_authorization"},
        attached_refs={"tool_transcript_ref"},
    )

    assert result.passed is False
    assert "return_authorization_ref" in result.missing
    assert "PO_EXEC_RETURN_PROOF" in result.triggered_ids


def test_check_proof_obligations_passes_when_not_triggered() -> None:
    obligations = [
        ProofObligation(
            po_id="PO_REFUND_PROOF",
            when={"action": "issue_refund"},
            must_attach=("tool_transcript_ref", "refund_id_ref"),
        ),
    ]

    result = check_proof_obligations(
        obligations,
        context={"action": "lookup_order"},
        attached_refs=set(),
    )

    assert result.passed is True
    assert result.missing == ()
    assert result.triggered_ids == ()
