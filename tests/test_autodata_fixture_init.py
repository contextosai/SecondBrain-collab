"""Tests for sb autodata fixture-init — vault-grounded fixture scaffolding."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from brain.autodata.fixture_init import (
    DiscoveredSource,
    build_fixture,
    discover_sources,
    scaffold_fixture_from_vault,
)
from brain.autodata.fixtures import load_fixture

pytestmark = [pytest.mark.integration]


# ──────────────────────────────────────────────────────────────────────────────
# Discovery


def _seed_vault(root: Path) -> None:
    (root / "vault").mkdir(parents=True, exist_ok=True)
    (root / "vault" / "alpha.md").write_text(
        "# Alpha\n\nThis document discusses recursion.\n",
        encoding="utf-8",
    )
    (root / "vault" / "beta.md").write_text(
        "# Beta\n\nThis document discusses BFS.\n",
        encoding="utf-8",
    )
    (root / "vault" / "subdir").mkdir(parents=True, exist_ok=True)
    (root / "vault" / "subdir" / "gamma.md").write_text(
        "# Gamma\n\nThis is in a subdirectory.\n",
        encoding="utf-8",
    )
    (root / "vault" / "skip.txt").write_text("not markdown", encoding="utf-8")


def test_discover_sources_resolves_globs(tmp_path: Path):
    _seed_vault(tmp_path)
    sources = discover_sources(["vault/*.md"], root=tmp_path)
    assert len(sources) == 2
    assert {s.id for s in sources} == {"alpha", "beta"}
    assert {s.title for s in sources} == {"Alpha", "Beta"}


def test_discover_sources_respects_subdir_globs(tmp_path: Path):
    _seed_vault(tmp_path)
    sources = discover_sources(["vault/**/*.md"], root=tmp_path)
    assert {s.id for s in sources} == {"alpha", "beta", "gamma"}


def test_discover_sources_skips_non_markdown(tmp_path: Path):
    _seed_vault(tmp_path)
    sources = discover_sources(["vault/skip.txt"], root=tmp_path)
    assert sources == []


def test_discover_sources_dedupes_overlap(tmp_path: Path):
    """Multiple overlapping globs shouldn't yield the same file twice."""
    _seed_vault(tmp_path)
    sources = discover_sources(["vault/*.md", "vault/alpha.md"], root=tmp_path)
    ids = [s.id for s in sources]
    assert ids.count("alpha") == 1


def test_discover_extracts_h1_title_falls_back_to_stem(tmp_path: Path):
    _seed_vault(tmp_path)
    no_title = tmp_path / "vault" / "no_h1.md"
    no_title.write_text("Just a body paragraph, no heading.\n", encoding="utf-8")
    sources = discover_sources(["vault/no_h1.md"], root=tmp_path)
    assert sources[0].title == "no h1"


# ──────────────────────────────────────────────────────────────────────────────
# build_fixture


def test_build_fixture_emits_valid_shape():
    src = DiscoveredSource(
        path=Path("vault/foo.md"),
        id="foo",
        title="Foo",
        text="# Foo\n\nBody text long enough to chunk.",
    )
    fixture = build_fixture([src], name="autodata.test", weak_score=0.4, strong_score=0.85)
    assert fixture["name"] == "autodata.test"
    assert len(fixture["sources"]) == 1
    s = fixture["sources"][0]
    assert s["id"] == "foo"
    assert s["title"] == "Foo"
    # Challenger response must be parseable JSON with rubric.criteria
    parsed = json.loads(s["responses"]["challenger"])
    assert "rubric" in parsed
    assert isinstance(parsed["rubric"]["criteria"], list)
    assert s["responses"]["weak_score"] == 0.4
    assert s["responses"]["strong_score"] == 0.85


def test_build_fixture_disambiguates_id_collisions():
    a = DiscoveredSource(path=Path("a.md"), id="dup", title="A", text="A body")
    b = DiscoveredSource(path=Path("b.md"), id="dup", title="B", text="B body")
    fixture = build_fixture([a, b], name="x")
    ids = [s["id"] for s in fixture["sources"]]
    assert len(set(ids)) == 2  # collision was disambiguated


def test_build_fixture_validates_score_bounds():
    src = DiscoveredSource(path=Path("a.md"), id="a", title="A", text="t")
    with pytest.raises(ValueError):
        build_fixture([src], name="x", weak_score=1.5)
    with pytest.raises(ValueError):
        build_fixture([src], name="x", strong_score=-0.1)


def test_build_fixture_rejects_empty_input():
    with pytest.raises(ValueError):
        build_fixture([], name="x")


# ──────────────────────────────────────────────────────────────────────────────
# write_fixture round-trip via load_fixture


def test_write_fixture_round_trips_via_load_fixture(tmp_path: Path):
    _seed_vault(tmp_path)
    out = tmp_path / "autodata.vault.yaml"
    written, sources = scaffold_fixture_from_vault(globs=["vault/*.md"], output=out, root=tmp_path)
    assert written.exists()
    fixture = load_fixture(written)
    assert fixture.name.startswith("autodata.")
    assert len(fixture.sources) == len(sources) == 2
    # Each source has the canned QV response and a parseable challenger response.
    for fsource in fixture.sources:
        assert fsource.qv_response.startswith('{"passed":')
        json.loads(fsource.challenger_response)


# ──────────────────────────────────────────────────────────────────────────────
# AutoDataEvaluator runs against a vault-grounded fixture


def test_evaluator_runs_against_absolute_fixture_path(tmp_path: Path):
    """Pack name can now be an absolute path to a fixture YAML."""
    _seed_vault(tmp_path)
    fixture_path = tmp_path / "vault" / "autodata.fixture.yaml"
    scaffold_fixture_from_vault(
        globs=["vault/*.md"],
        output=fixture_path,
        root=tmp_path,
        weak_score=0.40,
        strong_score=0.85,
    )

    from brain.autotune.evaluators import AutoDataEvaluator
    from brain.autotune.registry import LaneRegistry

    spec = LaneRegistry().get("autodata")
    # Use the real repo workspace (it has the lane spec) but point pack at our fixture path.
    repo_root = Path(__file__).resolve().parent.parent
    evaluator = AutoDataEvaluator()
    result = evaluator.evaluate(
        spec=spec,
        workspace_root=repo_root,
        run_id="vault-fixture-test",
        pack=str(fixture_path),  # absolute path supported
    )
    assert result.primary_metric_name == "autodata_acceptance_rate"
    # Default weak=0.40 strong=0.85 → gap=0.45 → acceptance gates clear
    assert result.primary_metric_value == pytest.approx(1.0)


# ──────────────────────────────────────────────────────────────────────────────
# CLI


def test_cli_fixture_init_writes_file_and_reports(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    _seed_vault(tmp_path)
    out = tmp_path / "autodata.cli.yaml"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "autodata",
            "fixture-init",
            "vault/*.md",
            "--out",
            str(out),
            "--root",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Wrote fixture" in result.output
    assert out.exists()
    payload = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert len(payload["sources"]) == 2


def test_cli_fixture_init_json_emits_path_and_count(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    _seed_vault(tmp_path)
    out = tmp_path / "autodata.json.yaml"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "autodata",
            "fixture-init",
            "vault/*.md",
            "--out",
            str(out),
            "--root",
            str(tmp_path),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    parsed = json.loads(result.output)
    assert parsed["source_count"] == 2
    assert parsed["fixture_path"] == str(out.resolve())


def test_cli_fixture_init_errors_on_no_matches(tmp_path: Path):
    from typer.testing import CliRunner

    from brain.cli import app

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "autodata",
            "fixture-init",
            "vault/no-such-pattern-*.md",
            "--out",
            str(tmp_path / "x.yaml"),
            "--root",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1
