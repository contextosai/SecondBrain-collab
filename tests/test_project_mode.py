"""Tests for the project-mode harness (Arc 3).

See docs/harness/harness-comparison-and-improvement-plan.md.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from brain.agent.project_mode import (
    Feature,
    FeatureStore,
    bootstrap_project,
    enhance_project,
    startup_brief,
)
from brain.agent.project_mode.bootstrap import (
    BEHAVIOR_REPLAY_FILE_NAME,
    FEATURES_FILE_NAME,
    INIT_SCRIPT_NAME,
    PROGRESS_FILE_NAME,
    PROJECT_DIR_NAME,
)

pytestmark = [pytest.mark.integration]


def _has_git() -> bool:
    return shutil.which("git") is not None


# ---------------------------------------------------------------------------
# bootstrap_project
# ---------------------------------------------------------------------------


def test_bootstrap_creates_expected_layout(tmp_path: Path):
    res = bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    assert res.created is True
    assert (tmp_path / PROJECT_DIR_NAME).is_dir()
    assert (tmp_path / PROJECT_DIR_NAME / INIT_SCRIPT_NAME).is_file()
    assert (tmp_path / PROJECT_DIR_NAME / FEATURES_FILE_NAME).is_file()
    assert (tmp_path / PROJECT_DIR_NAME / PROGRESS_FILE_NAME).is_file()
    assert (tmp_path / PROJECT_DIR_NAME / BEHAVIOR_REPLAY_FILE_NAME).is_file()
    # init.sh is executable
    assert (tmp_path / PROJECT_DIR_NAME / INIT_SCRIPT_NAME).stat().st_mode & 0o100


def test_bootstrap_dry_run_does_not_write(tmp_path: Path):
    res = bootstrap_project(tmp_path, name="demo", do_git_commit=False, dry_run=True)
    assert res.dry_run is True
    assert res.created is False
    assert res.planned_files
    assert not (tmp_path / PROJECT_DIR_NAME).exists()


def test_bootstrap_seeds_behavior_replay_skeleton(tmp_path: Path):
    bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    behavior = tmp_path / PROJECT_DIR_NAME / BEHAVIOR_REPLAY_FILE_NAME
    text = behavior.read_text(encoding="utf-8")
    assert "schema_version: 1" in text
    assert "behavior_placeholder" in text
    assert "sb quality replay-create" in text


def test_bootstrap_seeds_default_placeholder_feature(tmp_path: Path):
    res = bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    assert len(res.initial_features) == 1
    assert res.initial_features[0].passes is False


def test_bootstrap_writes_valid_json_features(tmp_path: Path):
    bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    payload = json.loads(
        (tmp_path / PROJECT_DIR_NAME / FEATURES_FILE_NAME).read_text(encoding="utf-8")
    )
    assert payload["schema_version"] == 1
    assert isinstance(payload["features"], list)
    assert payload["features"][0]["passes"] is False


def test_bootstrap_is_idempotent(tmp_path: Path):
    first = bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    second = bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    assert first.created is True
    assert second.created is False
    assert second.skipped_reason == "already_bootstrapped"


def test_enhance_backfills_missing_behavior_replay(tmp_path: Path):
    bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    behavior = tmp_path / PROJECT_DIR_NAME / BEHAVIOR_REPLAY_FILE_NAME
    behavior.unlink()

    dry = enhance_project(tmp_path, dry_run=True)
    assert dry.dry_run is True
    assert dry.bootstrapped is True
    assert dry.planned_files == [behavior]
    assert not behavior.exists()

    applied = enhance_project(tmp_path)
    assert applied.bootstrapped is True
    assert applied.created_files == [behavior]
    assert behavior.exists()


def test_enhance_reports_unbootstrapped_project(tmp_path: Path):
    result = enhance_project(tmp_path, dry_run=True)
    assert result.bootstrapped is False
    assert result.skipped_reason == "not_bootstrapped"


def test_bootstrap_seed_features_overrides_default(tmp_path: Path):
    seed = [
        Feature(id="feat_1", description="login works", passes=False),
        Feature(id="feat_2", description="logout works", passes=True),
    ]
    res = bootstrap_project(tmp_path, name="demo", initial_features=seed, do_git_commit=False)
    assert {f.id for f in res.initial_features} == {"feat_1", "feat_2"}
    loaded = FeatureStore(res.features_file).load()
    assert loaded[0].id == "feat_1"
    assert loaded[1].passes is True


@pytest.mark.skipif(not _has_git(), reason="git not available")
def test_bootstrap_commits_when_git_enabled(tmp_path: Path):
    res = bootstrap_project(tmp_path, name="demo", do_git_commit=True)
    assert res.git_initialised is True
    assert res.git_committed is True
    # Confirm there's exactly one commit and it touches .sb/
    log = subprocess.run(
        ["git", "log", "--name-only", "--pretty=format:%s"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "bootstrap project-mode scaffolding" in log.stdout
    assert ".sb/" in log.stdout


# ---------------------------------------------------------------------------
# FeatureStore
# ---------------------------------------------------------------------------


def test_feature_store_roundtrip(tmp_path: Path):
    p = tmp_path / "features.json"
    store = FeatureStore(p)
    assert store.exists() is False
    assert store.load() == []
    store.save([Feature(id="a", description="alpha"), Feature(id="b", description="beta")])
    items = store.load()
    assert [f.id for f in items] == ["a", "b"]


def test_feature_store_update_passes(tmp_path: Path):
    p = tmp_path / "features.json"
    store = FeatureStore(p)
    store.save([Feature(id="a", description="alpha")])
    assert store.update_passes("a", passes=True) is True
    assert store.load()[0].passes is True
    assert store.update_passes("missing", passes=True) is False


def test_feature_store_next_incomplete(tmp_path: Path):
    p = tmp_path / "features.json"
    store = FeatureStore(p)
    store.save(
        [
            Feature(id="a", description="done", passes=True),
            Feature(id="b", description="todo", passes=False),
        ]
    )
    nxt = store.next_incomplete()
    assert nxt is not None
    assert nxt.id == "b"


def test_feature_store_summary(tmp_path: Path):
    p = tmp_path / "features.json"
    store = FeatureStore(p)
    store.save(
        [
            Feature(id="a", description="done", passes=True),
            Feature(id="b", description="todo", passes=False),
            Feature(id="c", description="todo", passes=False),
        ]
    )
    s = store.summary()
    assert s == {"total": 3, "passed": 1, "remaining": 2}


def test_feature_store_handles_corrupt_json(tmp_path: Path):
    p = tmp_path / "features.json"
    p.write_text("{broken", encoding="utf-8")
    assert FeatureStore(p).load() == []


# ---------------------------------------------------------------------------
# startup_brief
# ---------------------------------------------------------------------------


def test_startup_brief_unbootstrapped_dir(tmp_path: Path):
    brief = startup_brief(tmp_path)
    assert brief.bootstrapped is False
    assert brief.next_feature is None
    assert brief.feature_summary == {"total": 0, "passed": 0, "remaining": 0}


def test_startup_brief_after_bootstrap(tmp_path: Path):
    bootstrap_project(
        tmp_path,
        name="demo",
        initial_features=[
            Feature(id="a", description="done", passes=True),
            Feature(id="b", description="todo", passes=False),
        ],
        do_git_commit=False,
    )
    brief = startup_brief(tmp_path)
    assert brief.bootstrapped is True
    assert brief.init_script_present is True
    assert brief.next_feature is not None
    assert brief.next_feature.id == "b"
    assert brief.feature_summary == {"total": 2, "passed": 1, "remaining": 1}


@pytest.mark.skipif(not _has_git(), reason="git not available")
def test_startup_brief_includes_recent_commits(tmp_path: Path):
    bootstrap_project(tmp_path, name="demo", do_git_commit=True)
    brief = startup_brief(tmp_path)
    assert brief.recent_commits, "expected at least the bootstrap commit"
    assert any("bootstrap" in line for line in brief.recent_commits)


def test_startup_brief_to_dict_serialises(tmp_path: Path):
    bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    payload = startup_brief(tmp_path).to_dict()
    json.dumps(payload)  # must be JSON-serialisable


# ---------------------------------------------------------------------------
# CLI smoke
# ---------------------------------------------------------------------------


def test_cli_init_and_status(tmp_path: Path):
    import typer

    from brain.cli import project as project_cli

    app = typer.Typer()
    project_cli.register(app)
    runner = CliRunner()

    init_result = runner.invoke(
        app, ["init", "demo", "--root", str(tmp_path), "--no-git", "--json"]
    )
    assert init_result.exit_code == 0, init_result.output
    payload = json.loads(init_result.output)
    assert payload["created"] is True
    assert payload["dry_run"] is False
    assert payload["behavior_replay_file"].endswith(BEHAVIOR_REPLAY_FILE_NAME)

    status_result = runner.invoke(app, ["status", "--root", str(tmp_path), "--json"])
    assert status_result.exit_code == 0, status_result.output
    brief_payload = json.loads(status_result.output)
    assert brief_payload["bootstrapped"] is True


def test_cli_init_dry_run_preview(tmp_path: Path):
    import typer

    from brain.cli import project as project_cli

    app = typer.Typer()
    project_cli.register(app)
    runner = CliRunner()

    result = runner.invoke(app, ["init", "demo", "--root", str(tmp_path), "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["dry_run"] is True
    assert payload["created"] is False
    assert any(path.endswith(BEHAVIOR_REPLAY_FILE_NAME) for path in payload["planned_files"])
    assert not (tmp_path / PROJECT_DIR_NAME).exists()


def test_cli_enhance_dry_run_preview(tmp_path: Path):
    import typer

    from brain.cli import project as project_cli

    bootstrap_project(tmp_path, name="demo", do_git_commit=False)
    behavior = tmp_path / PROJECT_DIR_NAME / BEHAVIOR_REPLAY_FILE_NAME
    behavior.unlink()

    app = typer.Typer()
    project_cli.register(app)
    runner = CliRunner()

    result = runner.invoke(app, ["enhance", "--root", str(tmp_path), "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["dry_run"] is True
    assert payload["bootstrapped"] is True
    assert payload["planned_files"] == [str(behavior)]
    assert not behavior.exists()
