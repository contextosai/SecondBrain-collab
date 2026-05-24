from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from brain.capabilities import validate_capability_bundle_file
from brain.cli import app
from brain.company_brain import (
    build_company_brain_capability_bundle,
    compile_company_brain,
    default_company_brain_db_path,
    diff_company_brain_reports,
    list_company_brain_baselines,
    load_company_brain_baseline,
    render_company_brain_diff_markdown,
    render_company_brain_markdown,
    render_company_brain_skill_files,
    save_company_brain_baseline,
    write_company_brain_skill_files,
)
from brain.skills.validator import SkillValidationSeverity, validate_skill_folder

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


def test_company_brain_compiler_extracts_cited_operating_map(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)

    report = compile_company_brain(tmp_path, company="Acme")

    assert report.company == "Acme"
    assert report.summary.source_count == 1
    assert report.summary.entry_counts["process"] == 1
    assert report.summary.entry_counts["policy"] == 1
    assert report.summary.entry_counts["decision"] == 1
    assert report.summary.entry_counts["open_loop"] == 1
    assert report.summary.skill_count == 2
    assert all(entry.citations for entry in report.operating_map)
    process = next(entry for entry in report.operating_map if entry.kind == "process")
    assert process.owner == "Support Ops"
    assert process.citations[0].source_path.endswith("ops.md")


def test_company_brain_compiles_agent_skill_drafts(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)

    report = compile_company_brain(tmp_path, company="Acme")
    skill = next(skill for skill in report.skills if "Refund" in skill.title)

    assert skill.skill_id == "company.support-refund-process"
    assert "company-brain" in skill.tags
    assert any("manager approval" in instruction for instruction in skill.instructions)
    assert skill.source_entry_ids
    assert skill.citations


def test_company_brain_capability_bundle_projection_is_valid(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    report = compile_company_brain(tmp_path, company="Acme")

    bundle = build_company_brain_capability_bundle(report)

    assert bundle.id == "company-brain.acme"
    assert bundle.prompt_packs
    assert bundle.eval_suites[0].coverage_targets == sorted(
        f"prompt_pack:{prompt.id}" for prompt in bundle.prompt_packs
    )


def test_company_brain_markdown_render_includes_sources(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    report = compile_company_brain(tmp_path, company="Acme")

    markdown = render_company_brain_markdown(report)

    assert "# Acme Company Brain" in markdown
    assert "Support Refund Process" in markdown
    assert "ops.md:1" in markdown


def test_company_brain_cli_outputs_json(test_env, tmp_path: Path) -> None:
    _write_company_notes(tmp_path)

    result = runner.invoke(app, ["company-brain", "compile", str(tmp_path), "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "secondbrain.company_brain.v1"
    assert payload["summary"]["entry_counts"]["process"] == 1


def test_company_brain_cli_writes_capability_bundle(test_env, tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    out = tmp_path / "company-brain.json"

    result = runner.invoke(
        app,
        [
            "company-brain",
            "compile",
            str(tmp_path),
            "--format",
            "capability-bundle",
            "--out",
            str(out),
        ],
    )

    assert result.exit_code == 0, result.output
    assert out.exists()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["id"].startswith("company-brain.")
    validation = validate_capability_bundle_file(out)
    assert validation.valid is True


def test_company_brain_renders_valid_skill_files(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    report = compile_company_brain(tmp_path, company="Acme")

    skill_files = render_company_brain_skill_files(report)

    names = {skill_file.skill_name for skill_file in skill_files}
    assert "company-support-refund-process" in names
    assert all(skill_file.relative_path.endswith("/SKILL.md") for skill_file in skill_files)
    assert "source_skill_id" in skill_files[0].content


def test_company_brain_writes_valid_skill_folders(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    report = compile_company_brain(tmp_path, company="Acme")
    output = tmp_path / "skills"

    result = write_company_brain_skill_files(report, output)

    assert len(result.written) == 2
    for skill_file in result.written:
        errors = validate_skill_folder(output / skill_file.skill_name, strict=True)
        assert [error for error in errors if error.severity == SkillValidationSeverity.ERROR] == []


def test_company_brain_skill_writer_skips_existing_without_force(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    report = compile_company_brain(tmp_path, company="Acme")
    output = tmp_path / "skills"

    first = write_company_brain_skill_files(report, output)
    second = write_company_brain_skill_files(report, output)

    assert len(first.written) == 2
    assert second.written == []
    assert {item["reason"] for item in second.skipped} == {"exists"}


def test_company_brain_cli_writes_skill_folders(test_env, tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    output = tmp_path / "generated-skills"

    result = runner.invoke(
        app,
        [
            "company-brain",
            "skills-write",
            str(tmp_path),
            "--out",
            str(output),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert len(payload["written"]) == 2
    assert (output / "company-support-refund-process" / "SKILL.md").exists()


def test_company_brain_db_status_uses_standalone_path_without_runtime_init(test_env) -> None:
    result = runner.invoke(app, ["company-brain", "db", "status", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    db_path = default_company_brain_db_path(test_env["state"])
    assert payload["db_path"] == str(db_path)
    assert payload["exists"] is False
    assert payload["initialized"] is False
    assert not db_path.exists()
    assert not (test_env["state"] / "runtime.db").exists()
    assert not (test_env["state"] / "knowledge.db").exists()


def test_company_brain_db_init_creates_only_company_brain_db(test_env) -> None:
    result = runner.invoke(app, ["company-brain", "db", "init", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    db_path = default_company_brain_db_path(test_env["state"])
    assert payload["db_path"] == str(db_path)
    assert payload["initialized"] is True
    assert db_path.exists()
    assert not (test_env["state"] / "runtime.db").exists()
    assert not (test_env["state"] / "knowledge.db").exists()


def test_company_brain_db_rejects_existing_secondbrain_db_paths(test_env) -> None:
    runtime_db = test_env["state"] / "runtime.db"

    result = runner.invoke(
        app,
        ["company-brain", "db", "init", "--db-path", str(runtime_db)],
    )

    assert result.exit_code == 1
    assert "must be standalone" in result.output
    assert not runtime_db.exists()


def test_company_brain_db_store_persists_local_compile(test_env, tmp_path: Path) -> None:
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
    payload = json.loads(result.stdout)
    db_path = default_company_brain_db_path(test_env["state"])
    assert payload["stored"]["db_path"] == str(db_path)
    assert payload["stored"]["method"] == "ingest_report"
    assert payload["stored"]["entry_count"] == 4
    assert payload["status"]["knowledge_atom_count"] == 4
    assert payload["status"]["run_count"] == 1
    assert db_path.exists()
    assert not (test_env["state"] / "runtime.db").exists()
    assert not (test_env["state"] / "knowledge.db").exists()


def test_company_brain_diff_detects_semantic_drift(tmp_path: Path) -> None:
    notes = _write_company_notes(tmp_path)
    baseline = compile_company_brain(tmp_path, company="Acme")
    notes.write_text(
        notes.read_text(encoding="utf-8").replace(
            "If refund value is over $500, get manager approval.",
            "If refund value is over $750, get finance approval.",
        ),
        encoding="utf-8",
    )

    current = compile_company_brain(tmp_path, company="Acme")
    diff = diff_company_brain_reports(baseline, current)

    assert diff.summary.changed is True
    assert diff.summary.entry_changed == 1
    assert diff.summary.skill_changed == 1
    assert any(change.subject == "entry" and "body" in change.fields for change in diff.changes)


def test_company_brain_diff_ignores_compile_timestamp_drift(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    baseline = compile_company_brain(tmp_path, company="Acme")
    current = compile_company_brain(tmp_path, company="Acme")

    diff = diff_company_brain_reports(baseline, current)

    assert diff.summary.changed is False
    assert diff.changes == []


def test_company_brain_diff_markdown_renders_changes(tmp_path: Path) -> None:
    notes = _write_company_notes(tmp_path)
    baseline = compile_company_brain(tmp_path, company="Acme")
    notes.write_text(
        notes.read_text(encoding="utf-8")
        + "\n# Incident Runbook\n- Triage customer impact.\n- Escalate to on-call.\n",
        encoding="utf-8",
    )
    current = compile_company_brain(tmp_path, company="Acme")

    markdown = render_company_brain_diff_markdown(diff_company_brain_reports(baseline, current))

    assert "# Company Brain Diff" in markdown
    assert "Incident Runbook" in markdown
    assert "Skills added" in markdown


def test_company_brain_cli_diffs_baseline_report(test_env, tmp_path: Path) -> None:
    notes = _write_company_notes(tmp_path)
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        compile_company_brain(tmp_path, company="Acme").model_dump_json(indent=2),
        encoding="utf-8",
    )
    notes.write_text(
        notes.read_text(encoding="utf-8").replace(
            "If refund value is over $500, get manager approval.",
            "If refund value is over $750, get finance approval.",
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "company-brain",
            "diff",
            str(baseline_path),
            str(tmp_path),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "secondbrain.company_brain.diff.v1"
    assert payload["summary"]["changed"] is True
    assert payload["summary"]["entry_changed"] == 1


def test_company_brain_cli_diff_can_fail_on_drift(test_env, tmp_path: Path) -> None:
    notes = _write_company_notes(tmp_path)
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        compile_company_brain(tmp_path, company="Acme").model_dump_json(indent=2),
        encoding="utf-8",
    )
    notes.write_text(
        notes.read_text(encoding="utf-8") + "\nTODO: Confirm refund ledger owner.\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "company-brain",
            "diff",
            str(baseline_path),
            str(tmp_path),
            "--fail-on-drift",
        ],
    )

    assert result.exit_code == 1
    assert "Total changes" in result.output


def test_company_brain_baseline_store_round_trips_report(tmp_path: Path) -> None:
    _write_company_notes(tmp_path)
    report = compile_company_brain(tmp_path, company="Acme")
    state_dir = tmp_path / "state"

    info = save_company_brain_baseline(report, state_dir, name="review")
    loaded = load_company_brain_baseline(state_dir, name="review")
    listed = list_company_brain_baselines(state_dir)

    assert Path(info.path).exists()
    assert info.name == "review"
    assert info.company == "Acme"
    assert loaded.company == report.company
    assert [item.name for item in listed] == ["review"]


def test_company_brain_cli_snapshot_lists_and_diffs_named_baseline(
    test_env,
    tmp_path: Path,
) -> None:
    notes = _write_company_notes(tmp_path)

    snapshot = runner.invoke(
        app,
        [
            "company-brain",
            "snapshot",
            str(tmp_path),
            "--name",
            "active",
            "--company",
            "Acme",
            "--json",
        ],
    )
    assert snapshot.exit_code == 0, snapshot.output
    saved = json.loads(snapshot.stdout)["saved"]
    assert saved["name"] == "active"
    assert Path(saved["path"]).exists()

    baselines = runner.invoke(app, ["company-brain", "baselines", "--json"])
    assert baselines.exit_code == 0, baselines.output
    payload = json.loads(baselines.stdout)
    assert [item["name"] for item in payload["baselines"]] == ["active"]

    notes.write_text(
        notes.read_text(encoding="utf-8").replace(
            "If refund value is over $500, get manager approval.",
            "If refund value is over $750, get finance approval.",
        ),
        encoding="utf-8",
    )
    diff = runner.invoke(app, ["company-brain", "diff", "active", str(tmp_path), "--json"])

    assert diff.exit_code == 0, diff.output
    diff_payload = json.loads(diff.stdout)
    assert diff_payload["summary"]["changed"] is True
    assert diff_payload["summary"]["entry_changed"] == 1


def test_company_brain_cli_rejects_invalid_baseline_name(test_env, tmp_path: Path) -> None:
    _write_company_notes(tmp_path)

    result = runner.invoke(
        app,
        [
            "company-brain",
            "snapshot",
            str(tmp_path),
            "--name",
            "../escape",
        ],
    )

    assert result.exit_code == 1
    assert "baseline names" in result.output
