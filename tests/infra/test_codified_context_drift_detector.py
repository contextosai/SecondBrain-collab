"""Tests for codified-context drift detection."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from brain.context import CodifiedContextService, ContextDriftDetector

pytestmark = [pytest.mark.integration]


def _registry(tmp_path: Path) -> Path:
    path = tmp_path / "context_subsystems.yaml"
    path.write_text(
        "version: '1.0'\n"
        "subsystems:\n"
        "  - id: orchestrator\n"
        "    description: orchestration\n"
        "    file_globs: ['brain/orchestrator/*.py']\n"
        "    spec_docs: ['docs/contextos_to_secondbrain_mapping.md']\n"
        "    keywords: ['orchestrator']\n",
        encoding="utf-8",
    )
    return path


def test_detect_reports_stale_subsystem_when_specs_unchanged(monkeypatch, tmp_path: Path) -> None:
    def _fake_run(*args, **kwargs):
        _ = (args, kwargs)
        return subprocess.CompletedProcess(
            args=["git"],
            returncode=0,
            stdout="brain/orchestrator/runtime.py\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)

    service = CodifiedContextService(registry_path=_registry(tmp_path), workspace_root=tmp_path)
    detector = ContextDriftDetector(codified_context=service, workspace_root=tmp_path)
    report = detector.detect(base_ref="HEAD~1", strict=False)

    assert report.status == "warning"
    assert report.stale_subsystems
    assert report.stale_subsystems[0].subsystem_id == "orchestrator"


def test_detect_is_clean_when_spec_changes_with_source(monkeypatch, tmp_path: Path) -> None:
    def _fake_run(*args, **kwargs):
        _ = (args, kwargs)
        return subprocess.CompletedProcess(
            args=["git"],
            returncode=0,
            stdout="brain/orchestrator/runtime.py\ndocs/contextos_to_secondbrain_mapping.md\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)

    service = CodifiedContextService(registry_path=_registry(tmp_path), workspace_root=tmp_path)
    detector = ContextDriftDetector(codified_context=service, workspace_root=tmp_path)
    report = detector.detect(base_ref="HEAD~1", strict=True)

    assert report.status == "clean"
    assert report.strict_blocked is False
