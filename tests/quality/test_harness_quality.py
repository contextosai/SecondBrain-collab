from __future__ import annotations

from pathlib import Path

import pytest

from brain.quality.harness import HarnessFinding, HarnessQualityService
from brain.quality.harness_matchers import (
    HarnessMatcher,
    HarnessMatcherRegistry,
    built_in_matcher_registry,
)
from brain.quality.harness_models import HarnessCandidate

pytestmark = [pytest.mark.integration]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_harness_models_are_json_serializable() -> None:
    finding = HarnessFinding(
        id="harness:test",
        severity="warning",
        surface="tests",
        role="test-strategy",
        title="Needs a test",
        evidence={"path": "brain/example.py"},
        fix_hint="Add a focused unit test.",
        gate="HITL",
    )

    payload = finding.model_dump(mode="json")

    assert payload["id"] == "harness:test"
    assert payload["evidence"]["path"] == "brain/example.py"


def test_harness_audit_detects_file_rule_and_skill_signals(tmp_path: Path) -> None:
    _write(
        tmp_path / "brain" / "large.py",
        "\n".join(f"line_{idx} = {idx}" for idx in range(8)),
    )
    _write(
        tmp_path / "tools" / "layer_rules.toml",
        """
[[rule]]
id = "demo-rule"
source = "brain.kernel"
targets = ["brain.cli"]
""".strip(),
    )
    _write(
        tmp_path / "skills" / "reviewer" / "SKILL.md",
        """---
name: reviewer
description: Reviews code.
---
# Reviewer
Check the work.
""",
    )

    service = HarnessQualityService(
        repo_root=tmp_path,
        skill_roots=[tmp_path / "skills"],
        rules_path=tmp_path / "tools" / "layer_rules.toml",
    )

    report = service.audit(max_file_lines=7, include_quality=False)

    assert report.summary["oversized_file_count"] == 1
    assert report.oversized_agent_hostile_files[0]["path"] == "brain/large.py"
    assert report.summary["missing_remediation_hint_count"] == 1
    assert report.missing_remediation_hints[0]["rule_id"] == "demo-rule"
    assert report.summary["stale_rule_count"] == 1
    assert report.stale_rules[0]["skill"] == "reviewer"
    assert any(item.fix_hint for item in report.findings)


def test_harness_audit_defaults_to_six_hundred_line_limit(tmp_path: Path) -> None:
    _write(
        tmp_path / "brain" / "within_limit.py",
        "\n".join(f"line_{idx} = {idx}" for idx in range(600)),
    )
    _write(
        tmp_path / "brain" / "over_limit.py",
        "\n".join(f"line_{idx} = {idx}" for idx in range(601)),
    )

    service = HarnessQualityService(repo_root=tmp_path)

    report = service.audit(include_quality=False)

    assert report.summary["oversized_file_count"] == 1
    assert report.oversized_agent_hostile_files[0]["path"] == "brain/over_limit.py"
    assert report.oversized_agent_hostile_files[0]["max_file_lines"] == 600
    assert not any("Agent-hostile file size" in item.title for item in report.findings)

    changed_report = service.audit(
        changed_files=["brain/over_limit.py"],
        include_quality=False,
    )

    assert any("brain/over_limit.py" in item.title for item in changed_report.findings)


def test_harness_audit_ignores_obsidian_plugin_state(tmp_path: Path) -> None:
    _write(
        tmp_path / ".obsidian" / "plugins" / "smart-connections" / "main.js",
        "\n".join(f"line_{idx} = {idx}" for idx in range(1000)),
    )

    service = HarnessQualityService(repo_root=tmp_path)

    report = service.audit(include_quality=False)

    assert report.summary["oversized_file_count"] == 0


def test_harness_audit_reports_docs_hygiene(tmp_path: Path) -> None:
    _write(tmp_path / "AGENTS.md", "# Agents\n\nRead the repo.\n")
    _write(tmp_path / "docs" / "pages-index.md", "# Documentation Index\n\nstale\n")
    _write(tmp_path / "docs" / "README.md", "# Docs\n\nCurrent docs hub.\n")
    _write(
        tmp_path / "docs" / "plan" / "demo-plan.md",
        "# Demo Plan\n\nStatus: proposed\n\nVerification:\n\n- `pytest -q tests`\n",
    )
    _write(tmp_path / "mkdocs.yml", "nav:\n  - Home: README.md\n")
    _write(
        tmp_path / "docs" / "contributor" / "component-test-entrypoints.md",
        "# Component Test Entrypoints\n",
    )

    service = HarnessQualityService(repo_root=tmp_path)

    report = service.audit(include_quality=False)

    categories = {item["category"] for item in report.docs_hygiene}
    assert "agents_missing_docs_index" in categories
    assert "docs_index_stale" in categories
    assert "plan_shape" in categories
    assert "plan_missing_nav" in categories
    assert "plan_missing_test_entrypoint" in categories
    assert report.summary["docs_hygiene_count"] == len(report.docs_hygiene)
    assert any(finding.surface == "docs" for finding in report.findings)


def test_harness_review_role_scans_changed_files(tmp_path: Path) -> None:
    target = tmp_path / "brain" / "runtime" / "danger.py"
    _write(
        target,
        """
import subprocess

subprocess.run("echo unsafe", shell=True)
""".strip(),
    )
    service = HarnessQualityService(repo_root=tmp_path)

    report = service.review(
        role="security-policy",
        changed_only=True,
        changed_files=["brain/runtime/danger.py"],
    )

    assert report.role == "security-policy"
    assert report.changed_files == ["brain/runtime/danger.py"]
    assert any("shell=True" in item.evidence.get("pattern", "") for item in report.findings)


def test_harness_matcher_registry_orders_by_noise_and_overrides(tmp_path: Path) -> None:
    def precise_factory(path: Path, rel_path: str) -> list[HarnessCandidate]:
        return [
            HarnessCandidate(
                candidate_id="precise",
                matcher_id="demo.precise",
                role="reliability",
                surface="runtime",
                noise_tier="precise",
                path=rel_path,
                title="Precise",
            )
        ]

    def noisy_factory(path: Path, rel_path: str) -> list[HarnessCandidate]:
        return [
            HarnessCandidate(
                candidate_id="noisy",
                matcher_id="demo.noisy",
                role="reliability",
                surface="runtime",
                noise_tier="noisy",
                path=rel_path,
                title="Noisy",
            )
        ]

    registry = HarnessMatcherRegistry(
        [
            HarnessMatcher(
                "demo.noisy", "reliability", "runtime", "noisy", frozenset({".py"}), noisy_factory
            ),
            HarnessMatcher(
                "demo.precise",
                "reliability",
                "runtime",
                "precise",
                frozenset({".py"}),
                precise_factory,
            ),
            HarnessMatcher(
                "demo.noisy", "reliability", "runtime", "normal", frozenset({".md"}), noisy_factory
            ),
        ]
    )
    target = tmp_path / "example.py"
    _write(target, "print('ok')\n")

    assert [matcher.matcher_id for matcher in registry.all()] == ["demo.precise", "demo.noisy"]
    assert [item.candidate_id for item in registry.scan_file(target, "example.py")] == ["precise"]


def test_built_in_matchers_cover_agentic_security_fixtures(tmp_path: Path) -> None:
    target = tmp_path / "brain" / "agent" / "runner.py"
    _write(
        target,
        """
import subprocess

SYSTEM_PROMPT = f"Use this prompt with api_key {api_key}"

def run(agent):
    while True:
        agent.step()
    subprocess.run(["codex", "run"])
""".strip(),
    )

    candidates = built_in_matcher_registry().scan_file(target, "brain/agent/runner.py")

    matcher_ids = {item.matcher_id for item in candidates}
    assert "harness.security.prompt-secret-leak" in matcher_ids
    assert "harness.runtime.uncapped-agent-loop" in matcher_ids
    assert "harness.reliability.subprocess-timeout" in matcher_ids


def test_harness_pipeline_persists_processes_revalidates_and_exports(tmp_path: Path) -> None:
    target = tmp_path / "brain" / "runtime" / "danger.py"
    _write(
        target,
        """
import subprocess

subprocess.run(["echo", "unsafe"])
""".strip(),
    )
    service = HarnessQualityService(repo_root=tmp_path, work_db_path=tmp_path / "work.db")

    scan = service.scan_pipeline(path_filter="brain/runtime")
    assert scan["stats"]["candidates_found"] == 1

    processed = service.process_pipeline()
    assert processed["stats"]["records_processed"] == 1
    status = service.status_pipeline()
    assert status["findings"]["total"] == 1

    first = service.revalidate_pipeline()
    assert first["stats"]["verdict_counts"]["true-positive"] == 1
    record = service.pipeline.store.get_record("brain/runtime/danger.py")
    assert record is not None
    history_len = len(record.analysis_history)

    _write(
        target,
        """
import subprocess

subprocess.run(["echo", "safe"], timeout=5)
""".strip(),
    )
    second = service.revalidate_pipeline(force=True)
    assert second["stats"]["verdict_counts"]["fixed"] == 1
    record = service.pipeline.store.get_record("brain/runtime/danger.py")
    assert record is not None
    assert len(record.analysis_history) > history_len

    enriched = service.enrich_pipeline()
    assert enriched["stats"]["records_enriched"] == 1
    exported = service.export_pipeline(fmt="json")
    assert exported["status"]["findings"]["total"] == 1


def test_harness_gc_turns_replay_backlog_into_proposals(tmp_path: Path) -> None:
    class FakeQualityService:
        def summary(self, *, run_limit: int) -> dict:
            assert run_limit == 100
            return {
                "counts": {"runs": 1},
                "replay_backlog": [
                    {
                        "case_id": "replay:trace:abc",
                        "target_suite": "internal_replay:repl_prompt",
                        "priority": 4.0,
                        "failure_signatures": ["failed"],
                    }
                ],
                "top_regressions": [
                    {
                        "kind": "runtime",
                        "title": "Repeated timeout",
                        "score": 2.0,
                    }
                ],
            }

    service = HarnessQualityService(repo_root=tmp_path, quality_service=FakeQualityService())

    report = service.gc(last="7d")

    kinds = {item.kind for item in report.proposals}
    assert {"docs", "replay_case", "lint"} <= kinds
    assert report.source_summary["replay_backlog"] == 1
    assert "docs_hygiene" in report.source_summary


def test_harness_audit_ignores_recursive_internal_replay_backlog(tmp_path: Path) -> None:
    _write(tmp_path / "AGENTS.md", "# Agent guide\n")
    _write(tmp_path / "brain" / "runtime.py", "def ok():\n    return True\n")

    class FakeQualityService:
        def summary(self, run_limit: int = 50) -> dict[str, object]:
            _ = run_limit
            return {
                "replay_backlog": [
                    {
                        "case_id": "replay:suite:eval:eval_failed_replay",
                        "source_quality_run_id": "suite:eval:eval_failed_replay",
                        "target_suite": "internal_replay:suite_artifact",
                        "failure_signatures": [
                            "status:failed",
                            "suite_failed:internal_replay:suite_artifact",
                        ],
                    },
                    {
                        "case_id": "replay:suite:grounded:overall",
                        "source_quality_run_id": "suite:grounded:overall",
                        "target_suite": "internal_replay:suite_artifact",
                        "failure_signatures": ["status:failed"],
                    },
                ],
            }

    service = HarnessQualityService(repo_root=tmp_path, quality_service=FakeQualityService())

    report = service.audit()

    assert [item["case_id"] for item in report.missing_replay_eval_coverage] == [
        "replay:suite:grounded:overall"
    ]
