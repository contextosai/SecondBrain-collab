from __future__ import annotations

import json
from pathlib import Path

from brain.skills.loader import scan_skill_roots
from brain.skills.optimizer_plan import build_skill_optimization_plan
from brain.skills.optimizer_run import (
    SCHEMA_VERSION,
    default_optimizer_run_dir,
    initialize_skill_optimizer_run,
    load_optimizer_run_state,
    next_optimizer_candidate_path,
    next_optimizer_proposal_path,
    record_candidate_in_optimizer_run_file,
    record_candidate_in_optimizer_run_state,
    record_edit_proposal_in_optimizer_run_file,
    record_edit_proposal_in_optimizer_run_state,
    record_gate_in_optimizer_run_file,
    record_gate_in_optimizer_run_state,
    summarize_optimizer_run_state,
)
from brain.skills.selection_gate import evaluate_selection_gate


def _write_skill(skill_dir: Path, frontmatter: str, body: str = "# Body") -> Path:
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\n{frontmatter}\n---\n{body}\n",
        encoding="utf-8",
    )
    return skill_dir


def _manifest(tmp_path: Path):
    root = tmp_path / "skills"
    _write_skill(
        root / "run-skill",
        "\n".join(
            [
                "name: run-skill",
                'description: "Use when testing optimizer run state."',
                'version: "1.0.0"',
                "triggers:",
                '  - "optimize run skill"',
                '  - "test run state"',
                "tests:",
                '  - "pytest tests/skills"',
                "performance:",
                "  baseline_score: 0.4",
            ]
        ),
    )
    return scan_skill_roots([root])[0]


def test_default_optimizer_run_dir_is_skill_scoped() -> None:
    run_dir = default_optimizer_run_dir("Review Skill", now=None)

    assert str(run_dir).startswith("out/skill-optimizer/review-skill-")


def test_initialize_skill_optimizer_run_writes_plan_state_and_baseline(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    plan = build_skill_optimization_plan(manifest, skill_root=manifest.path.parent)
    run_dir = tmp_path / "runs" / "run-skill"

    state = initialize_skill_optimizer_run(
        manifest=manifest,
        plan=plan,
        run_dir=run_dir,
        created_at="2026-05-27T00:00:00+00:00",
    )

    assert state["schema_version"] == SCHEMA_VERSION
    assert state["run_id"] == "run-skill-20260527T000000Z"
    assert state["counters"] == {"gates": 0, "accepted": 0, "rejected": 0}
    assert state["proposals"] == []
    assert state["candidates"] == []
    assert Path(state["artifacts"]["state_path"]).is_file()
    assert Path(state["artifacts"]["plan_path"]).is_file()
    assert Path(state["artifacts"]["baseline_skill"]).read_text(encoding="utf-8").startswith("---")
    loaded = load_optimizer_run_state(run_dir)
    assert loaded["run_id"] == state["run_id"]


def test_record_gate_in_optimizer_run_state_tracks_best_candidate() -> None:
    state = {
        "schema_version": SCHEMA_VERSION,
        "run_id": "run-1",
        "status": "active",
        "skill": {"name": "run-skill"},
        "objective": "improve",
        "artifacts": {},
        "best": {"source": "baseline", "score": None},
        "counters": {"gates": 0, "accepted": 0, "rejected": 0},
        "gates": [],
    }
    accepted = evaluate_selection_gate(baseline_score=0.4, candidate_score=0.5)

    updated = record_gate_in_optimizer_run_state(
        state,
        gate=accepted,
        candidate={"path": "/tmp/candidate.md", "content_hash": "abc123"},
        antahkarana={"trace_id": "trace-1", "karma_action_id": "karma-1"},
        created_at="2026-05-27T00:00:00+00:00",
    )

    assert state["gates"] == []
    assert updated["counters"] == {"gates": 1, "accepted": 1, "rejected": 0}
    assert updated["best"] == {
        "source": "candidate",
        "score": 0.5,
        "path": "/tmp/candidate.md",
        "content_hash": "abc123",
        "gate_index": 0,
    }
    assert updated["gates"][0]["antahkarana"]["trace_id"] == "trace-1"


def test_record_gate_in_optimizer_run_file_preserves_rejection(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    plan = build_skill_optimization_plan(manifest, skill_root=manifest.path.parent)
    state = initialize_skill_optimizer_run(
        manifest=manifest,
        plan=plan,
        run_dir=tmp_path / "runs" / "run-skill",
        created_at="2026-05-27T00:00:00+00:00",
    )
    rejected = evaluate_selection_gate(baseline_score=0.4, candidate_score=0.4)

    updated = record_gate_in_optimizer_run_file(
        Path(state["artifacts"]["state_path"]),
        gate=rejected,
        rejected_buffer_path="/tmp/rejected.json",
        created_at="2026-05-27T00:01:00+00:00",
    )

    assert updated["counters"] == {"gates": 1, "accepted": 0, "rejected": 1}
    assert updated["best"]["source"] == "baseline"
    assert updated["gates"][0]["rejected_buffer_path"] == "/tmp/rejected.json"
    raw = json.loads(Path(state["artifacts"]["state_path"]).read_text(encoding="utf-8"))
    assert raw["gates"][0]["gate"]["reason"] == "tie_rejected"
    assert summarize_optimizer_run_state(raw)["latest_gate"]["accepted"] is False


def test_record_edit_proposal_in_optimizer_run_state_keeps_compact_history() -> None:
    state = {
        "schema_version": SCHEMA_VERSION,
        "run_id": "run-1",
        "status": "active",
        "skill": {"name": "run-skill"},
        "objective": "improve",
        "artifacts": {},
        "best": {"source": "baseline", "score": None},
        "counters": {"gates": 0, "accepted": 0, "rejected": 0},
        "proposals": [],
        "gates": [],
    }
    proposal = {
        "schema_version": "secondbrain.skill_edit_proposal.v1",
        "evidence_summary": {"total_records": 3},
        "selected_patterns": [{"text": "missed citation"}],
        "patch": {"edits": [{"op": "append"}]},
        "warnings": [],
    }

    updated = record_edit_proposal_in_optimizer_run_state(
        state,
        proposal=proposal,
        proposal_path="/tmp/proposal.yaml",
        created_at="2026-05-27T00:02:00+00:00",
    )

    assert updated["proposals"][0]["proposal_path"] == "/tmp/proposal.yaml"
    assert updated["proposals"][0]["edit_count"] == 1
    summary = summarize_optimizer_run_state(updated)
    assert summary["proposal_count"] == 1
    assert summary["latest_proposal"]["selected_patterns"][0]["text"] == "missed citation"


def test_record_edit_proposal_in_optimizer_run_file_uses_next_proposal_path(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    plan = build_skill_optimization_plan(manifest, skill_root=manifest.path.parent)
    state = initialize_skill_optimizer_run(
        manifest=manifest,
        plan=plan,
        run_dir=tmp_path / "runs" / "run-skill",
        created_at="2026-05-27T00:00:00+00:00",
    )
    proposal_path = next_optimizer_proposal_path(Path(state["artifacts"]["state_path"]))
    proposal = {
        "schema_version": "secondbrain.skill_edit_proposal.v1",
        "evidence_summary": {"total_records": 1},
        "selected_patterns": [],
        "patch": {"edits": []},
        "warnings": ["no patterns"],
    }

    updated = record_edit_proposal_in_optimizer_run_file(
        Path(state["artifacts"]["state_path"]),
        proposal=proposal,
        proposal_path=str(proposal_path),
        created_at="2026-05-27T00:02:00+00:00",
    )

    assert proposal_path.name == "proposal-001.yaml"
    assert updated["proposals"][0]["warnings"] == ["no patterns"]


def test_record_candidate_in_optimizer_run_state_keeps_validation_summary() -> None:
    state = {
        "schema_version": SCHEMA_VERSION,
        "run_id": "run-1",
        "status": "active",
        "skill": {"name": "run-skill"},
        "objective": "improve",
        "artifacts": {},
        "best": {"source": "baseline", "score": None},
        "counters": {"gates": 0, "accepted": 0, "rejected": 0},
        "proposals": [],
        "candidates": [],
        "gates": [],
    }

    updated = record_candidate_in_optimizer_run_state(
        state,
        candidate={
            "path": "/tmp/candidate-001.SKILL.md",
            "content_hash": "abc123",
            "source_proposal_path": "/tmp/proposal-001.yaml",
            "apply_report_path": "/tmp/candidate-001.apply-report.json",
            "applied_count": 1,
            "skipped_count": 0,
            "changed": True,
            "validation": {"valid": True, "errors": [], "warnings": []},
        },
        created_at="2026-05-27T00:03:00+00:00",
    )

    assert updated["candidates"][0]["path"] == "/tmp/candidate-001.SKILL.md"
    assert updated["candidates"][0]["validation"]["valid"] is True
    summary = summarize_optimizer_run_state(updated)
    assert summary["candidate_count"] == 1
    assert summary["latest_candidate"]["content_hash"] == "abc123"


def test_record_candidate_in_optimizer_run_file_uses_next_candidate_path(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    plan = build_skill_optimization_plan(manifest, skill_root=manifest.path.parent)
    state = initialize_skill_optimizer_run(
        manifest=manifest,
        plan=plan,
        run_dir=tmp_path / "runs" / "run-skill",
        created_at="2026-05-27T00:00:00+00:00",
    )
    candidate_path = next_optimizer_candidate_path(Path(state["artifacts"]["state_path"]))

    updated = record_candidate_in_optimizer_run_file(
        Path(state["artifacts"]["state_path"]),
        candidate={
            "path": str(candidate_path),
            "content_hash": "abc123",
            "applied_count": 1,
            "skipped_count": 0,
            "changed": True,
            "validation": {"valid": True, "errors": [], "warnings": []},
        },
        created_at="2026-05-27T00:03:00+00:00",
    )

    assert candidate_path.name == "candidate-001.SKILL.md"
    assert updated["candidates"][0]["path"] == str(candidate_path)
