from __future__ import annotations

from pathlib import Path

import yaml

from brain.skills.evidence import (
    IMPROVEMENTS_HEADING,
    SCHEMA_VERSION,
    build_skill_edit_proposal,
    load_skill_evidence,
    rank_evidence_patterns,
    summarize_skill_evidence,
)
from brain.skills.loader import scan_skill_roots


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
        root / "evidence-skill",
        "\n".join(
            [
                "name: evidence-skill",
                'description: "Use when testing evidence proposals."',
                "triggers:",
                '  - "optimize evidence skill"',
                '  - "test evidence proposal"',
                "tests:",
                '  - "pytest tests/skills"',
            ]
        ),
    )
    return scan_skill_roots([root])[0]


def test_load_skill_evidence_accepts_jsonl_and_normalizes_scores(tmp_path: Path) -> None:
    evidence = tmp_path / "rollouts.jsonl"
    evidence.write_text(
        "\n".join(
            [
                '{"task_id":"a","score":2,"max_score":4,"verifier_feedback":"missed citation"}',
                '{"task_id":"b","verdict":"pass","feedback":"kept concise"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    records = load_skill_evidence([evidence])

    assert [record.task_id for record in records] == ["a", "b"]
    assert records[0].normalized_score == 0.5
    assert records[1].normalized_score == 1.0


def test_summarize_and_rank_evidence_patterns(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence.yaml"
    evidence.write_text(
        yaml.safe_dump(
            {
                "cases": [
                    {
                        "task_id": "fail-1",
                        "score": 0.2,
                        "failure_pattern": "Missed source citation",
                    },
                    {
                        "task_id": "fail-2",
                        "score": 0.4,
                        "failure_pattern": "Missed source citation",
                    },
                    {
                        "task_id": "pass-1",
                        "score": 1.0,
                        "feedback": "kept answer brief",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    records = load_skill_evidence([evidence])

    summary = summarize_skill_evidence(records)
    patterns = rank_evidence_patterns(records)

    assert summary["total_records"] == 3
    assert summary["failure_records"] == 2
    assert summary["success_records"] == 1
    assert patterns[0].source_type == "failure"
    assert patterns[0].support_count == 2
    assert patterns[0].text == "Missed source citation"


def test_build_skill_edit_proposal_creates_apply_edits_payload(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    evidence = tmp_path / "rollouts.jsonl"
    evidence.write_text(
        "\n".join(
            [
                '{"task_id":"a","score":0.2,"failure_pattern":"Missing source citation"}',
                '{"task_id":"b","score":0.3,"failure_pattern":"Missing source citation"}',
                '{"task_id":"c","score":1.0,"feedback":"Answer stayed focused"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    proposal = build_skill_edit_proposal(
        manifest,
        skill_text=(manifest.path / "SKILL.md").read_text(encoding="utf-8"),
        evidence=load_skill_evidence([evidence]),
        edit_budget=2,
    )

    assert proposal["schema_version"] == SCHEMA_VERSION
    assert proposal["selected_patterns"][0]["support_count"] == 2
    assert proposal["patch"]["edits"][0]["op"] == "append"
    assert IMPROVEMENTS_HEADING in proposal["patch"]["edits"][0]["content"]
    assert "Missing source citation" in proposal["patch"]["edits"][0]["content"]


def test_build_skill_edit_proposal_inserts_under_existing_heading(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    evidence = tmp_path / "rollouts.jsonl"
    evidence.write_text(
        '{"task_id":"a","score":0.2,"failure_pattern":"Weak final check"}\n',
        encoding="utf-8",
    )
    skill_text = (manifest.path / "SKILL.md").read_text(encoding="utf-8")
    skill_text = f"{skill_text}\n{IMPROVEMENTS_HEADING}\n"

    proposal = build_skill_edit_proposal(
        manifest,
        skill_text=skill_text,
        evidence=load_skill_evidence([evidence]),
    )

    edit = proposal["patch"]["edits"][0]
    assert edit["op"] == "insert_after"
    assert edit["target"] == IMPROVEMENTS_HEADING
    assert IMPROVEMENTS_HEADING not in edit["content"]
