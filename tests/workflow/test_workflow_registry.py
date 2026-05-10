"""Workflow registry precedence and lint tests."""

from __future__ import annotations

from pathlib import Path

from brain.config import get_settings
from brain.state import run_migrations
from brain.workflows import WorkflowRegistry


def _write_workflow(path: Path, *, workflow_id: str, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                f"id: {workflow_id}",
                "version: 1.0.0",
                f"title: {title}",
                "steps:",
                "  - id: s1",
                "    type: synthesize",
                "    template: done",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def test_registry_overlay_overrides_committed(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    committed = tmp_path / "committed"
    overlay = tmp_path / "overlay"
    _write_workflow(committed / "same.yaml", workflow_id="same", title="Committed")
    _write_workflow(overlay / "same.yaml", workflow_id="same", title="Overlay")

    registry = WorkflowRegistry(
        settings=settings,
        workflow_paths=[str(committed)],
        workflow_overlay_paths=[str(overlay)],
        db_path=settings.paths.db_path,
    )

    row = registry.get_workflow("same", include_disabled=True)
    assert row is not None
    assert row.spec.title == "Overlay"


def test_registry_lint_reports_invalid_spec(tmp_path: Path, test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    bad = tmp_path / "bad.yaml"
    bad.write_text("id: bad\nversion: 1.0.0\ntitle: bad\nsteps: []\n", encoding="utf-8")

    registry = WorkflowRegistry(settings=settings, db_path=settings.paths.db_path)
    result = registry.lint_workflow(bad)
    assert result.valid is False
    assert result.errors
