"""CLI lifecycle tests for sb skills validate/show/add/create/pack."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _write_skill(skill_dir: Path, fm_yaml: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{fm_yaml}\n---\n{body}",
        encoding="utf-8",
    )
    return skill_dir


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


class TestSkillsValidate:
    def test_validate_valid_skill(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "good-skill",
            'name: good-skill\ndescription: "A good skill."',
        )
        result = runner.invoke(app, ["skills", "validate", "--path", str(skills_root), "--json"])
        assert result.exit_code == 0
        payload = _load_json(result.stdout)
        assert payload["total_errors"] == 0
        assert payload["results"][0]["valid"] is True

    def test_validate_invalid_skill(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        d = skills_root / "BadName"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("---\nname: BadName\ndescription: bad\n---\n# Body\n")
        result = runner.invoke(app, ["skills", "validate", "--path", str(skills_root), "--json"])
        assert result.exit_code == 1
        payload = _load_json(result.stdout)
        assert payload["total_errors"] > 0

    def test_validate_strict_mode(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "no-triggers",
            'name: no-triggers\ndescription: "Just a plain description without triggers."',
        )
        result = runner.invoke(
            app, ["skills", "validate", "--path", str(skills_root), "--strict", "--json"]
        )
        payload = _load_json(result.stdout)
        assert payload["total_warnings"] > 0

    def test_validate_empty_root(self, test_env):
        temp_dir = test_env["temp_dir"]
        empty = temp_dir / "empty_skills"
        empty.mkdir()
        result = runner.invoke(app, ["skills", "validate", "--path", str(empty)])
        assert result.exit_code == 0


class TestSkillsShow:
    def test_show_meta_only(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "shown",
            'name: shown\ndescription: "Shown skill."',
            body="# Detailed body",
        )
        result = runner.invoke(
            app, ["skills", "show", "shown", "--path", str(skills_root), "--meta-only", "--json"]
        )
        assert result.exit_code == 0
        payload = _load_json(result.stdout)
        assert payload["name"] == "shown"
        assert "body" not in payload

    def test_show_full(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skill_dir = _write_skill(
            skills_root / "full-show",
            'name: full-show\ndescription: "Full show skill."',
            body="# Full body here",
        )
        rules_dir = skill_dir / "rules"
        rules_dir.mkdir()
        (rules_dir / "quality.md").write_text("Show this rule.", encoding="utf-8")
        result = runner.invoke(
            app, ["skills", "show", "full-show", "--path", str(skills_root), "--json"]
        )
        assert result.exit_code == 0
        payload = _load_json(result.stdout)
        assert "body" in payload
        assert "Full body here" in payload["body"]
        assert payload["linked_files"] == {"rules/quality.md": "Show this rule."}

    def test_show_not_found(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skills_root.mkdir(parents=True, exist_ok=True)
        result = runner.invoke(app, ["skills", "show", "nonexistent", "--path", str(skills_root)])
        assert result.exit_code == 1


class TestSkillsOptimizePlan:
    def test_optimize_plan_json(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        evidence = temp_dir / "rollouts.jsonl"
        evidence.write_text('{"task_id":"case-1","score":0.5}\n', encoding="utf-8")
        _write_skill(
            skills_root / "optimizable",
            "\n".join(
                [
                    "name: optimizable",
                    'description: "Use when planning skill optimization."',
                    'version: "1.0.0"',
                    "triggers:",
                    '  - "optimize this skill"',
                    '  - "improve this skill"',
                    "negative_triggers: []",
                    "allowed_tools: []",
                    "required_tools: []",
                    "trust_level: local",
                    "safety_class: standard",
                    "examples:",
                    '  - "Draft a bounded optimization plan."',
                    "tests:",
                    '  - "sb skills validate --path skills --strict"',
                    "performance:",
                    "  baseline_score: 0.5",
                ]
            ),
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "optimize-plan",
                "optimizable",
                "--path",
                str(skills_root),
                "--objective",
                "Improve reliability on replay evidence.",
                "--evidence",
                str(evidence),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["skill"]["name"] == "optimizable"
        assert payload["objective"] == "Improve reliability on replay evidence."
        assert (
            payload["optimizer_contract"]["validation_gate"]["policy"]
            == "strictly_improves_selection_score"
        )
        assert payload["default_loop"]["edit_budget"]["initial"] == 4
        assert payload["warnings"] == []

    def test_optimize_plan_writes_yaml(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "plan-write",
            'name: plan-write\ndescription: "Use when writing optimization plans."',
        )
        output = temp_dir / "plan.yaml"

        result = runner.invoke(
            app,
            [
                "skills",
                "optimize-plan",
                "plan-write",
                "--path",
                str(skills_root),
                "--output",
                str(output),
            ],
        )

        assert result.exit_code == 0, result.stdout
        assert output.exists()
        assert "schema_version: secondbrain.skill_optimization_plan.v1" in output.read_text(
            encoding="utf-8"
        )


class TestSkillsOptimizeRun:
    def test_optimize_start_creates_run_artifacts(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        run_dir = temp_dir / "runs" / "optimizable"
        _write_skill(
            skills_root / "optimizable",
            "\n".join(
                [
                    "name: optimizable",
                    'description: "Use when starting skill optimization."',
                    'version: "1.0.0"',
                    "triggers:",
                    '  - "optimize this skill"',
                    '  - "improve this skill"',
                    "tests:",
                    '  - "sb skills validate --path skills --strict"',
                    "performance:",
                    "  baseline_score: 0.5",
                ]
            ),
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "optimize-start",
                "optimizable",
                "--path",
                str(skills_root),
                "--run-dir",
                str(run_dir),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        state_path = Path(payload["run"]["artifacts"]["state_path"])
        assert payload["run"]["schema_version"] == "secondbrain.skill_optimizer_run.v1"
        assert payload["run"]["skill"]["name"] == "optimizable"
        assert state_path.is_file()
        assert Path(payload["run"]["artifacts"]["plan_path"]).is_file()
        assert Path(payload["run"]["artifacts"]["baseline_skill"]).is_file()

    def test_optimize_status_reads_run_directory(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        run_dir = temp_dir / "runs" / "status-skill"
        _write_skill(
            skills_root / "status-skill",
            'name: status-skill\ndescription: "Use when testing optimizer status."',
        )
        start = runner.invoke(
            app,
            [
                "skills",
                "optimize-start",
                "status-skill",
                "--path",
                str(skills_root),
                "--run-dir",
                str(run_dir),
                "--json",
            ],
        )
        assert start.exit_code == 0, start.stdout

        result = runner.invoke(
            app,
            ["skills", "optimize-status", str(run_dir), "--json"],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["skill"]["name"] == "status-skill"
        assert payload["counters"] == {"gates": 0, "accepted": 0, "rejected": 0}


class TestSkillsProposeEdits:
    def test_propose_edits_writes_patch_and_updates_run_state(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        run_dir = temp_dir / "runs" / "proposal-skill"
        evidence = temp_dir / "rollouts.jsonl"
        evidence.write_text(
            "\n".join(
                [
                    '{"task_id":"a","score":0.2,"failure_pattern":"Missing source citation"}',
                    '{"task_id":"b","score":0.3,"failure_pattern":"Missing source citation"}',
                    '{"task_id":"c","score":1.0,"feedback":"Answer stayed concise"}',
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        _write_skill(
            skills_root / "proposal-skill",
            'name: proposal-skill\ndescription: "Use when testing edit proposals."',
        )
        start = runner.invoke(
            app,
            [
                "skills",
                "optimize-start",
                "proposal-skill",
                "--path",
                str(skills_root),
                "--run-dir",
                str(run_dir),
                "--json",
            ],
        )
        assert start.exit_code == 0, start.stdout

        result = runner.invoke(
            app,
            [
                "skills",
                "propose-edits",
                "proposal-skill",
                "--path",
                str(skills_root),
                "--evidence",
                str(evidence),
                "--edit-budget",
                "2",
                "--run-state",
                str(run_dir),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["proposal"]["schema_version"] == "secondbrain.skill_edit_proposal.v1"
        assert payload["proposal"]["evidence_summary"]["failure_records"] == 2
        assert payload["proposal"]["patch"]["edits"][0]["op"] == "append"
        assert payload["output"].endswith("proposal-001.yaml")
        assert Path(payload["output"]).is_file()
        assert payload["run"]["proposal_count"] == 1
        state = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        assert state["proposals"][0]["edit_count"] == 1


class TestSkillsBuildCandidate:
    def test_build_candidate_writes_candidate_report_and_run_state(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        run_dir = temp_dir / "runs" / "candidate-skill"
        proposal = temp_dir / "proposal.yaml"
        proposal.write_text(
            "patch:\n"
            "  edits:\n"
            "    - op: append\n"
            "      content: '## Checks\\n\\nValidate the final answer.'\n",
            encoding="utf-8",
        )
        _write_skill(
            skills_root / "candidate-skill",
            "\n".join(
                [
                    "name: candidate-skill",
                    'description: "Use when testing candidate build."',
                    "triggers:",
                    '  - "build candidate skill"',
                    '  - "materialize candidate"',
                    "tests:",
                    '  - "pytest tests/skills"',
                ]
            ),
        )
        start = runner.invoke(
            app,
            [
                "skills",
                "optimize-start",
                "candidate-skill",
                "--path",
                str(skills_root),
                "--run-dir",
                str(run_dir),
                "--json",
            ],
        )
        assert start.exit_code == 0, start.stdout

        result = runner.invoke(
            app,
            [
                "skills",
                "build-candidate",
                "candidate-skill",
                "--path",
                str(skills_root),
                "--edits",
                str(proposal),
                "--run-state",
                str(run_dir),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        candidate_path = Path(payload["candidate_written"])
        report_path = Path(payload["apply_report_written"])
        assert candidate_path.name == "candidate-001.SKILL.md"
        assert candidate_path.is_file()
        assert report_path.is_file()
        assert payload["validation"]["valid"] is True
        assert payload["run"]["candidate_count"] == 1
        state = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        assert state["candidates"][0]["path"] == str(candidate_path)

    def test_build_candidate_requires_destination(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        proposal = temp_dir / "proposal.yaml"
        proposal.write_text("edits:\n  - op: append\n    content: '## Checks'\n", encoding="utf-8")
        _write_skill(
            skills_root / "no-destination",
            'name: no-destination\ndescription: "Use when testing candidate destination."',
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "build-candidate",
                "no-destination",
                "--path",
                str(skills_root),
                "--edits",
                str(proposal),
                "--json",
            ],
        )

        assert result.exit_code == 1


class TestSkillsApplyEdits:
    def test_apply_edits_dry_run_json(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skill_dir = _write_skill(
            skills_root / "patchable",
            "\n".join(
                [
                    "name: patchable",
                    'description: "Use when testing patch application."',
                    'version: "1.0.0"',
                    "triggers:",
                    '  - "patch this skill"',
                    '  - "apply skill edits"',
                    "negative_triggers: []",
                    "allowed_tools: []",
                    "required_tools: []",
                    "trust_level: local",
                    "safety_class: standard",
                    "examples:",
                    '  - "Apply a bounded edit patch."',
                    "tests:",
                    '  - "sb skills validate --path skills --strict"',
                    "performance:",
                    "  baseline_score: 0.5",
                ]
            ),
            body="# Patchable\n\n## Instructions\n\n1. Keep current guidance.\n",
        )
        edits = temp_dir / "edits.yaml"
        edits.write_text(
            "\n".join(
                [
                    "edits:",
                    "  - op: replace",
                    '    target: "1. Keep current guidance."',
                    '    content: "1. Keep current guidance and verify the result."',
                ]
            ),
            encoding="utf-8",
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "apply-edits",
                "patchable",
                "--path",
                str(skills_root),
                "--edits",
                str(edits),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["dry_run"] is True
        assert payload["written"] is False
        assert payload["applied_count"] == 1
        assert payload["validation"]["valid"] is True
        assert "verify the result" not in (skill_dir / "SKILL.md").read_text(encoding="utf-8")

    def test_apply_edits_write_updates_skill(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skill_dir = _write_skill(
            skills_root / "write-patch",
            "\n".join(
                [
                    "name: write-patch",
                    'description: "Use when testing write patch application."',
                    'version: "1.0.0"',
                    "triggers:",
                    '  - "write a skill patch"',
                    '  - "apply a skill patch"',
                    "negative_triggers: []",
                    "allowed_tools: []",
                    "required_tools: []",
                    "trust_level: local",
                    "safety_class: standard",
                    "examples:",
                    '  - "Write a bounded edit patch."',
                    "tests:",
                    '  - "sb skills validate --path skills --strict"',
                    "performance:",
                    "  baseline_score: 0.5",
                ]
            ),
            body="# Write Patch\n\n## Instructions\n\n1. Keep current guidance.\n",
        )
        edits = temp_dir / "write-edits.yaml"
        edits.write_text(
            "\n".join(
                [
                    "edits:",
                    "  - op: append",
                    '    content: "## Checks\\n\\nValidate after writing."',
                ]
            ),
            encoding="utf-8",
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "apply-edits",
                "write-patch",
                "--path",
                str(skills_root),
                "--edits",
                str(edits),
                "--write",
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["written"] is True
        assert "Validate after writing." in (skill_dir / "SKILL.md").read_text(encoding="utf-8")


class TestSkillsGateCandidate:
    def test_gate_candidate_accepts_strict_improvement(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "gate-skill",
            'name: gate-skill\ndescription: "Use when testing selection gates."',
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "gate-candidate",
                "gate-skill",
                "--path",
                str(skills_root),
                "--baseline-score",
                "0.5",
                "--candidate-score",
                "0.6",
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["accepted"] is True
        assert payload["gate"]["reason"] == "strict_improvement"

    def test_gate_candidate_rejects_tie_and_writes_rejected_buffer(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        candidate = temp_dir / "candidate.SKILL.md"
        candidate.write_text("# candidate\n", encoding="utf-8")
        edit_report = temp_dir / "edit-report.json"
        edit_report.write_text(
            json.dumps({"reports": [{"index": 0, "status": "applied"}]}),
            encoding="utf-8",
        )
        rejected_buffer = temp_dir / "rejected.json"
        _write_skill(
            skills_root / "reject-skill",
            'name: reject-skill\ndescription: "Use when testing rejected skill gates."',
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "gate-candidate",
                "reject-skill",
                "--path",
                str(skills_root),
                "--baseline-score",
                "0.5",
                "--candidate-score",
                "0.5",
                "--candidate",
                str(candidate),
                "--edit-report",
                str(edit_report),
                "--rejected-buffer",
                str(rejected_buffer),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["accepted"] is False
        assert payload["gate"]["reason"] == "tie_rejected"
        assert payload["rejected_buffer_written"] == str(rejected_buffer.resolve())
        rejected = json.loads(rejected_buffer.read_text(encoding="utf-8"))
        assert rejected["schema_version"] == "secondbrain.skill_rejected_edit_buffer.v1"
        assert rejected["gate"]["reason"] == "tie_rejected"
        assert rejected["edit_report"]["reports"][0]["index"] == 0

    def test_gate_candidate_can_fail_on_reject(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "fail-gate",
            'name: fail-gate\ndescription: "Use when testing failed gate exits."',
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "gate-candidate",
                "fail-gate",
                "--path",
                str(skills_root),
                "--baseline-score",
                "0.5",
                "--candidate-score",
                "0.49",
                "--fail-on-reject",
                "--json",
            ],
        )

        assert result.exit_code == 1
        payload = _load_json(result.stdout)
        assert payload["gate"]["reason"] == "score_regressed"

    def test_gate_candidate_records_antahkarana_trace(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        antahkarana_db = temp_dir / "antahkarana.db"
        _write_skill(
            skills_root / "stack-gate",
            'name: stack-gate\ndescription: "Use when testing Antahkarana skill gates."',
        )

        result = runner.invoke(
            app,
            [
                "skills",
                "gate-candidate",
                "stack-gate",
                "--path",
                str(skills_root),
                "--baseline-score",
                "0.5",
                "--candidate-score",
                "0.45",
                "--antahkarana-db",
                str(antahkarana_db),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["accepted"] is False
        assert payload["antahkarana"]["schema_version"] == "secondbrain.skill_antahkarana_gate.v1"
        assert payload["antahkarana"]["signal"]["regret"] is True
        assert {item["layer"] for item in payload["antahkarana"]["impressions"]} >= {
            "karma",
            "chitta",
        }

    def test_gate_candidate_updates_optimizer_run_state(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        run_dir = temp_dir / "runs" / "stateful-gate"
        candidate = temp_dir / "candidate.SKILL.md"
        candidate.write_text("# candidate\n", encoding="utf-8")
        _write_skill(
            skills_root / "stateful-gate",
            'name: stateful-gate\ndescription: "Use when testing optimizer run gates."',
        )
        start = runner.invoke(
            app,
            [
                "skills",
                "optimize-start",
                "stateful-gate",
                "--path",
                str(skills_root),
                "--run-dir",
                str(run_dir),
                "--json",
            ],
        )
        assert start.exit_code == 0, start.stdout

        result = runner.invoke(
            app,
            [
                "skills",
                "gate-candidate",
                "stateful-gate",
                "--path",
                str(skills_root),
                "--baseline-score",
                "0.5",
                "--candidate-score",
                "0.6",
                "--candidate",
                str(candidate),
                "--run-state",
                str(run_dir),
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        assert payload["run_state_written"] == str((run_dir / "run.json").resolve())
        assert payload["run"]["counters"] == {"gates": 1, "accepted": 1, "rejected": 0}
        assert payload["run"]["best"]["path"] == str(candidate.resolve())
        run_state = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        assert run_state["gates"][0]["gate"]["reason"] == "strict_improvement"


class TestSkillsCreate:
    def test_create_scaffold(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        result = runner.invoke(
            app,
            ["skills", "create", "new-skill", "--path", str(skills_root), "-d", "Test skill."],
        )
        assert result.exit_code == 0
        skill_dir = skills_root / "new-skill"
        assert skill_dir.is_dir()
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.exists()
        content = skill_md.read_text()
        assert "name: new-skill" in content
        assert (skill_dir / "scripts").is_dir()
        assert (skill_dir / "references").is_dir()
        assert (skill_dir / "rules").is_dir()

    def test_create_scaffold_accepts_skill_creator_controls(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"

        result = runner.invoke(
            app,
            [
                "skills",
                "create",
                "briefing-writer",
                "--path",
                str(skills_root),
                "-d",
                "Use when writing a concise briefing skill from source notes.",
                "--trigger",
                "write an executive briefing",
                "--trigger",
                "turn notes into a briefing",
                "--negative-trigger",
                "optimize an existing skill",
                "--instruction",
                "Collect the audience, source notes, and target length.",
                "--success-criterion",
                "Briefing cites source notes and stays within the requested length.",
                "--failure-mode",
                "Do not invent source material.",
                "--example",
                "Write a one-page product launch briefing.",
                "--validation-command",
                "sb skills validate --path skills --strict",
                "--allowed-tool",
                "web.search",
                "--required-tool",
                "filesystem.write",
                "--trust-level",
                "reviewed",
                "--safety-class",
                "write",
                "--json",
            ],
        )

        assert result.exit_code == 0, result.stdout
        payload = _load_json(result.stdout)
        skill_dir = skills_root / "briefing-writer"
        assert payload["created"] == str(skill_dir.resolve())
        assert payload["files"] == [
            "SKILL.md",
            "references/creation_brief.yaml",
            "references/eval_cases.yaml",
        ]
        assert payload["validation_command"].endswith(" --strict")

        skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        creation_brief = (skill_dir / "references" / "creation_brief.yaml").read_text(
            encoding="utf-8"
        )
        eval_cases = (skill_dir / "references" / "eval_cases.yaml").read_text(encoding="utf-8")
        assert "## Activation Boundary" in skill_text
        assert "## Capability Contract" in skill_text
        assert "trust_level: reviewed" in skill_text
        assert "safety_class: write" in skill_text
        assert "<!-- SLOW_UPDATE_START -->" in skill_text
        assert "schema_version: secondbrain.skill_creation_brief.v1" in creation_brief
        assert "required_tools:" in creation_brief
        assert "schema_version: secondbrain.skill_eval_cases.v1" in eval_cases
        assert "selection_gate: candidate_score > baseline_score" in eval_cases

    def test_create_rejects_invalid_safety_metadata(self, test_env):
        temp_dir = test_env["temp_dir"]
        result = runner.invoke(
            app,
            [
                "skills",
                "create",
                "bad-safety",
                "--path",
                str(temp_dir / "skills"),
                "--safety-class",
                "root",
            ],
        )
        assert result.exit_code == 1
        assert "safety_class must be one of" in result.stdout

    def test_create_invalid_name(self, test_env):
        temp_dir = test_env["temp_dir"]
        result = runner.invoke(
            app, ["skills", "create", "BadName", "--path", str(temp_dir / "skills")]
        )
        assert result.exit_code == 1

    def test_create_already_exists(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(skills_root / "exists", 'name: exists\ndescription: "Exists."')
        result = runner.invoke(app, ["skills", "create", "exists", "--path", str(skills_root)])
        assert result.exit_code == 1


class TestSkillsAdd:
    def test_add_from_folder(self, test_env):
        temp_dir = test_env["temp_dir"]
        source = _write_skill(
            temp_dir / "source" / "imported",
            'name: imported\ndescription: "Imported skill."',
        )
        target = temp_dir / "target_skills"
        result = runner.invoke(app, ["skills", "add", str(source), "--path", str(target)])
        assert result.exit_code == 0
        assert (target / "imported" / "SKILL.md").exists()

    def test_add_from_zip(self, test_env):
        temp_dir = test_env["temp_dir"]
        source = _write_skill(
            temp_dir / "zip_source" / "zipped",
            'name: zipped\ndescription: "Zipped skill."',
        )
        zip_path = temp_dir / "zipped.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for f in source.rglob("*"):
                if f.is_file():
                    zf.write(f, str(f.relative_to(source.parent)))

        target = temp_dir / "target_skills2"
        result = runner.invoke(app, ["skills", "add", str(zip_path), "--path", str(target)])
        assert result.exit_code == 0
        assert (target / "zipped" / "SKILL.md").exists()

    def test_add_invalid_validation(self, test_env):
        temp_dir = test_env["temp_dir"]
        bad = temp_dir / "bad_source" / "BadSkill"
        bad.mkdir(parents=True)
        (bad / "SKILL.md").write_text("---\nname: BadSkill\ndescription: bad\n---\n")
        result = runner.invoke(app, ["skills", "add", str(bad), "--path", str(temp_dir / "tgt")])
        assert result.exit_code == 1


class TestSkillsPack:
    def test_pack_creates_zip(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        _write_skill(
            skills_root / "packable",
            'name: packable\ndescription: "Packable skill."',
        )
        out = temp_dir / "packable.zip"
        result = runner.invoke(
            app, ["skills", "pack", "packable", "--path", str(skills_root), "-o", str(out)]
        )
        assert result.exit_code == 0
        assert out.exists()
        with zipfile.ZipFile(out, "r") as zf:
            names = zf.namelist()
            assert any("SKILL.md" in n for n in names)

    def test_pack_not_found(self, test_env):
        temp_dir = test_env["temp_dir"]
        skills_root = temp_dir / "skills"
        skills_root.mkdir(parents=True, exist_ok=True)
        result = runner.invoke(app, ["skills", "pack", "nonexistent", "--path", str(skills_root)])
        assert result.exit_code == 1
