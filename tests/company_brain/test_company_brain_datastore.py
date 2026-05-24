from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from brain.cli import app
from brain.company_brain import (
    CompanyBrainDataStore,
    CompanyBrainEvidenceReceipt,
    CompanyBrainKnowledgeAtom,
    CompanyBrainSourceDocument,
    compile_company_brain,
    default_company_brain_db_path,
    dry_run_company_brain_skill,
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


def test_company_brain_datastore_initializes_separate_db(tmp_path: Path) -> None:
    db_path = tmp_path / "company-brain.db"
    store = CompanyBrainDataStore(db_path, initialize=False)

    assert store.status().initialized is False

    store.initialize()
    status = store.status()

    assert db_path.exists()
    assert status.initialized is True
    assert status.db_path == str(db_path)
    assert status.workspace_count == 0


def test_company_brain_datastore_round_trips_core_objects(tmp_path: Path) -> None:
    store = CompanyBrainDataStore(tmp_path / "company-brain.db")
    workspace = store.upsert_workspace_by_name("Acme")
    source = store.upsert_source_document(
        CompanyBrainSourceDocument(
            document_id="doc_1",
            workspace_id=workspace.workspace_id,
            source_path="/tmp/ops.md",
            title="ops.md",
            content_hash="abc123",
        )
    )
    receipt = store.upsert_evidence_receipt(
        CompanyBrainEvidenceReceipt(
            receipt_id="ev_1",
            workspace_id=workspace.workspace_id,
            document_id=source.document_id,
            source_path="/tmp/ops.md",
            evidence_hash="chunk123",
            excerpt="Refunds over $500 require manager approval.",
            metadata={"permissions": ["internal"]},
        )
    )
    atom = store.upsert_knowledge_atom(
        CompanyBrainKnowledgeAtom(
            atom_id="atom_1",
            workspace_id=workspace.workspace_id,
            kind="decision",
            title="Refund approval",
            statement="Refunds over $500 require manager approval.",
            receipt_ids=[receipt.receipt_id],
            tags=["support"],
        )
    )

    assert store.get_workspace(workspace.workspace_id) == workspace
    assert store.get_source_document(source.document_id) == source
    assert store.get_evidence_receipt(receipt.evidence_id) == receipt
    assert store.get_knowledge_atom(atom.atom_id) == atom
    assert store.status().knowledge_atom_count == 1


def test_company_brain_datastore_ingests_compile_report(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    report = compile_company_brain(tmp_path, company="Acme")
    store = CompanyBrainDataStore(tmp_path / "company-brain.db")

    run = store.ingest_report(report)
    status = store.status()

    assert run.status == "completed"
    assert status.workspace_count == 1
    assert status.source_document_count == 1
    assert status.knowledge_atom_count == 4
    assert status.evidence_receipt_count == 4
    assert status.procedure_skill_count == 2
    assert {atom.kind for atom in store.list_knowledge_atoms()} == {
        "decision",
        "open_loop",
        "policy",
        "process",
    }
    hits = store.search_knowledge_atoms_fts("refund approval", limit=3)
    assert hits
    assert any("Refund" in hit.atom.title for hit in hits)
    assert all(0.0 <= hit.score <= 1.0 for hit in hits)
    skills = store.list_procedure_skills()
    assert {skill.skill_id for skill in skills} == {
        "company.support-refund-process",
        "company.security-policy",
    }
    refund_skill = store.get_procedure_skill("company.support-refund-process")
    assert refund_skill is not None
    assert refund_skill.evidence_receipt_ids
    assert any("manager approval" in item for item in refund_skill.instructions)

    first_trace = dry_run_company_brain_skill(
        store,
        "company.support-refund-process",
        inputs={"order_id": "ord_123"},
    )
    second_trace = dry_run_company_brain_skill(store, "company.support-refund-process")

    assert first_trace.run_id != second_trace.run_id
    assert first_trace.mode == "dry_run"
    assert first_trace.status == "dry_run_completed"
    assert first_trace.step_count == len(refund_skill.instructions)
    assert first_trace.approval_required is True
    assert first_trace.inputs == {"order_id": "ord_123"}
    assert first_trace.evidence_receipt_ids == refund_skill.evidence_receipt_ids
    assert first_trace.policy_controls["side_effects_disabled"] is True
    assert all(step.status == "planned" for step in first_trace.steps)
    assert any(step.approval_required for step in first_trace.steps)
    assert store.get_procedure_skill_run(first_trace.run_id) == first_trace
    assert len(store.list_procedure_skill_runs(skill_id="company.support-refund-process")) == 2
    assert store.status().procedure_skill_run_count == 2
    assert store.status().run_count == 1


def test_company_brain_db_cli_uses_separate_state_db(test_env, tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    expected_db = default_company_brain_db_path(test_env["state"])

    init = runner.invoke(app, ["company-brain", "db", "init", "--json"])
    assert init.exit_code == 0, init.output
    init_payload = json.loads(init.stdout)
    assert init_payload["db_path"] == str(expected_db)
    assert expected_db.exists()

    ingest = runner.invoke(
        app,
        [
            "company-brain",
            "db",
            "ingest-local",
            str(tmp_path),
            "--company",
            "Acme",
            "--json",
        ],
    )
    assert ingest.exit_code == 0, ingest.output
    payload = json.loads(ingest.stdout)
    assert payload["stored"]["result"]["status"] == "completed"
    assert payload["status"]["knowledge_atom_count"] == 4
    assert payload["status"]["procedure_skill_count"] == 2

    status = runner.invoke(app, ["company-brain", "db", "status", "--json"])
    assert status.exit_code == 0, status.output
    status_payload = json.loads(status.stdout)
    assert status_payload["db_path"] == str(expected_db)
    assert status_payload["source_document_count"] == 1
    assert status_payload["procedure_skill_count"] == 2
    assert status_payload["procedure_skill_run_count"] == 0

    skills = runner.invoke(app, ["company-brain", "skills", "list", "--json"])
    assert skills.exit_code == 0, skills.output
    skills_payload = json.loads(skills.stdout)
    assert skills_payload["schema_version"] == "secondbrain.company_brain.skills.list.v1"
    assert skills_payload["skill_count"] == 2

    skill = runner.invoke(
        app,
        ["company-brain", "skills", "get", "company.support-refund-process", "--json"],
    )
    assert skill.exit_code == 0, skill.output
    skill_payload = json.loads(skill.stdout)
    assert skill_payload["schema_version"] == "secondbrain.company_brain.skills.get.v1"
    assert skill_payload["skill"]["evidence_receipt_ids"]

    run = runner.invoke(
        app,
        [
            "company-brain",
            "skills",
            "run",
            "company.support-refund-process",
            "--inputs-json",
            '{"order_id":"ord_123"}',
            "--json",
        ],
    )
    assert run.exit_code == 0, run.output
    run_payload = json.loads(run.stdout)
    trace = run_payload["run"]
    assert run_payload["schema_version"] == "secondbrain.company_brain.skills.run.v1"
    assert run_payload["db_path"] == str(expected_db)
    assert run_payload["skill_id"] == "company.support-refund-process"
    assert trace["mode"] == "dry_run"
    assert trace["status"] == "dry_run_completed"
    assert trace["step_count"] > 0
    assert trace["approval_required"] is True
    assert trace["inputs"] == {"order_id": "ord_123"}
    assert trace["evidence_receipt_ids"]
    assert trace["policy_controls"]["side_effects_disabled"] is True
    assert any(step["approval_required"] for step in trace["steps"])
    assert run_payload["status"]["procedure_skill_run_count"] == 1
    assert run_payload["status"]["run_count"] == 1

    status_after_run = runner.invoke(app, ["company-brain", "db", "status", "--json"])
    assert status_after_run.exit_code == 0, status_after_run.output
    status_after_run_payload = json.loads(status_after_run.stdout)
    assert status_after_run_payload["procedure_skill_run_count"] == 1
    assert status_after_run_payload["run_count"] == 1

    missing = runner.invoke(
        app,
        ["company-brain", "skills", "run", "company.missing-skill", "--json"],
    )
    assert missing.exit_code == 1
    assert "Company Brain skill not found" in missing.output

    invalid_inputs = runner.invoke(
        app,
        [
            "company-brain",
            "skills",
            "run",
            "company.support-refund-process",
            "--inputs-json",
            "[]",
            "--json",
        ],
    )
    assert invalid_inputs.exit_code == 1
    assert "--inputs-json must be a JSON object" in invalid_inputs.output
