"""Tests for brain.kernel.plugin_discovery."""

from __future__ import annotations

import json
from pathlib import Path
from textwrap import dedent

import pytest

from brain.kernel.plugin_discovery import (
    PluginDiscoveryError,
    PluginManifest,
    PluginSource,
    discover_plugins,
    load_plugin_module,
)


def _write_plugin(
    base: Path,
    kind: str,
    name: str,
    *,
    manifest_extra: dict | None = None,
    entry_module: str | None = None,
) -> Path:
    """Helper: write a minimally valid plugin to ``base/kind/name/``.

    Returns the plugin root.
    """

    root = base / kind / name
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": name,
        "kind": kind,
        "version": "1.0.0",
        "description": f"plugin {name}",
    }
    if manifest_extra:
        manifest.update(manifest_extra)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if entry_module is not None:
        (root / "entry.py").write_text(entry_module, encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# Basic discovery
# ---------------------------------------------------------------------------


class TestBasicDiscovery:
    def test_no_dirs_returns_empty(self):
        assert discover_plugins() == []

    def test_missing_bundled_dir_is_tolerated(self, tmp_path: Path):
        result = discover_plugins(bundled_dirs=[tmp_path / "does-not-exist"])
        assert result == []

    def test_missing_user_dir_is_tolerated(self, tmp_path: Path):
        result = discover_plugins(user_dir=tmp_path / "missing")
        assert result == []

    def test_discovers_bundled_plugins(self, tmp_path: Path):
        _write_plugin(tmp_path, "skill", "alpha")
        _write_plugin(tmp_path, "skill", "beta")
        result = discover_plugins(bundled_dirs=[tmp_path])
        names = [m.name for m in result]
        assert names == ["alpha", "beta"]  # sorted
        assert all(m.source == PluginSource.BUNDLED for m in result)

    def test_skips_hidden_directories(self, tmp_path: Path):
        _write_plugin(tmp_path, "skill", "visible")
        # Create a hidden plugin (dot-prefixed kind dir).
        hidden_kind = tmp_path / ".cache"
        hidden_kind.mkdir()
        _write_plugin(hidden_kind, "skill", "hidden_kind_plugin")
        # And a hidden plugin under a regular kind dir.
        (tmp_path / "skill" / ".bak").mkdir()
        result = discover_plugins(bundled_dirs=[tmp_path])
        assert [m.name for m in result] == ["visible"]


# ---------------------------------------------------------------------------
# Manifest validation
# ---------------------------------------------------------------------------


class TestManifestValidation:
    def test_missing_manifest_skipped(self, tmp_path: Path):
        (tmp_path / "skill" / "noplugin").mkdir(parents=True)
        result = discover_plugins(bundled_dirs=[tmp_path])
        assert result == []

    def test_malformed_json_skipped(self, tmp_path: Path):
        root = tmp_path / "skill" / "bad"
        root.mkdir(parents=True)
        (root / "manifest.json").write_text("{ not json", encoding="utf-8")
        result = discover_plugins(bundled_dirs=[tmp_path])
        assert result == []

    def test_missing_required_fields_skipped(self, tmp_path: Path):
        root = tmp_path / "skill" / "no-name"
        root.mkdir(parents=True)
        (root / "manifest.json").write_text(json.dumps({"kind": "skill"}), encoding="utf-8")
        result = discover_plugins(bundled_dirs=[tmp_path])
        assert result == []

    def test_non_object_manifest_skipped(self, tmp_path: Path):
        root = tmp_path / "skill" / "list"
        root.mkdir(parents=True)
        (root / "manifest.json").write_text("[1, 2]", encoding="utf-8")
        result = discover_plugins(bundled_dirs=[tmp_path])
        assert result == []

    def test_unknown_fields_kept_in_metadata(self, tmp_path: Path):
        _write_plugin(
            tmp_path,
            "skill",
            "rich",
            manifest_extra={"author": "Alice", "tags": ["x", "y"]},
        )
        result = discover_plugins(bundled_dirs=[tmp_path])
        assert len(result) == 1
        assert result[0].metadata["author"] == "Alice"
        assert result[0].metadata["tags"] == ["x", "y"]

    def test_known_fields_extracted(self, tmp_path: Path):
        _write_plugin(
            tmp_path,
            "skill",
            "named",
            manifest_extra={"entry_point": "entry.py"},
        )
        result = discover_plugins(bundled_dirs=[tmp_path])
        assert result[0].entry_point == "entry.py"
        assert result[0].version == "1.0.0"
        assert result[0].description == "plugin named"


# ---------------------------------------------------------------------------
# Precedence
# ---------------------------------------------------------------------------


class TestPrecedence:
    def test_user_overrides_bundled(self, tmp_path: Path):
        bundled = tmp_path / "bundled"
        user = tmp_path / "user"
        _write_plugin(bundled, "skill", "shared", manifest_extra={"version": "1.0"})
        _write_plugin(user, "skill", "shared", manifest_extra={"version": "2.0"})

        result = discover_plugins(bundled_dirs=[bundled], user_dir=user)
        assert len(result) == 1
        assert result[0].source == PluginSource.USER
        assert result[0].version == "2.0"
        # Shadowed entry preserved for UI surfacing.
        assert len(result[0].shadowed_by) == 1
        assert result[0].shadowed_by[0].source == PluginSource.BUNDLED
        assert result[0].shadowed_by[0].version == "1.0"

    def test_project_overrides_user(self, tmp_path: Path):
        bundled = tmp_path / "bundled"
        user = tmp_path / "user"
        project = tmp_path / "project"
        _write_plugin(bundled, "skill", "shared", manifest_extra={"version": "1.0"})
        _write_plugin(user, "skill", "shared", manifest_extra={"version": "2.0"})
        _write_plugin(project, "skill", "shared", manifest_extra={"version": "3.0"})

        result = discover_plugins(bundled_dirs=[bundled], user_dir=user, project_dir=project)
        assert len(result) == 1
        winner = result[0]
        assert winner.source == PluginSource.PROJECT
        assert winner.version == "3.0"
        # Both user and bundled appear under shadowed_by.
        shadows = {m.source for m in winner.shadowed_by}
        assert shadows == {PluginSource.USER, PluginSource.BUNDLED}

    def test_no_collision_keeps_both(self, tmp_path: Path):
        bundled = tmp_path / "bundled"
        user = tmp_path / "user"
        _write_plugin(bundled, "skill", "alpha")
        _write_plugin(user, "skill", "beta")

        result = discover_plugins(bundled_dirs=[bundled], user_dir=user)
        assert [m.name for m in result] == ["alpha", "beta"]
        # Neither shadowed.
        assert all(m.shadowed_by == [] for m in result)

    def test_different_kinds_same_name_no_collision(self, tmp_path: Path):
        bundled = tmp_path / "bundled"
        _write_plugin(bundled, "skill", "shared")
        _write_plugin(bundled, "provider", "shared")
        result = discover_plugins(bundled_dirs=[bundled])
        kinds = {m.kind for m in result}
        assert kinds == {"skill", "provider"}
        assert all(m.shadowed_by == [] for m in result)


# ---------------------------------------------------------------------------
# Kinds filter
# ---------------------------------------------------------------------------


class TestKindsFilter:
    def test_filter_to_one_kind(self, tmp_path: Path):
        _write_plugin(tmp_path, "skill", "s1")
        _write_plugin(tmp_path, "provider", "p1")
        _write_plugin(tmp_path, "routine", "r1")
        result = discover_plugins(bundled_dirs=[tmp_path], kinds_filter=["skill"])
        assert [m.name for m in result] == ["s1"]

    def test_filter_to_multiple_kinds(self, tmp_path: Path):
        _write_plugin(tmp_path, "skill", "s1")
        _write_plugin(tmp_path, "provider", "p1")
        result = discover_plugins(bundled_dirs=[tmp_path], kinds_filter=["skill", "provider"])
        kinds = {m.kind for m in result}
        assert kinds == {"skill", "provider"}

    def test_filter_empty_returns_nothing(self, tmp_path: Path):
        _write_plugin(tmp_path, "skill", "s1")
        result = discover_plugins(bundled_dirs=[tmp_path], kinds_filter=[])
        assert result == []


# ---------------------------------------------------------------------------
# load_plugin_module
# ---------------------------------------------------------------------------


class TestLoadPluginModule:
    def test_loads_filesystem_entry_point(self, tmp_path: Path):
        _write_plugin(
            tmp_path,
            "skill",
            "fileplugin",
            manifest_extra={"entry_point": "entry.py"},
            entry_module="VALUE = 42\n",
        )
        result = discover_plugins(bundled_dirs=[tmp_path])
        module = load_plugin_module(result[0])
        assert getattr(module, "VALUE", None) == 42

    def test_filesystem_entry_point_missing_raises(self, tmp_path: Path):
        _write_plugin(
            tmp_path,
            "skill",
            "ghost",
            manifest_extra={"entry_point": "nope.py"},
        )
        result = discover_plugins(bundled_dirs=[tmp_path])
        with pytest.raises(PluginDiscoveryError):
            load_plugin_module(result[0])

    def test_no_entry_point_raises(self, tmp_path: Path):
        _write_plugin(tmp_path, "skill", "empty")
        result = discover_plugins(bundled_dirs=[tmp_path])
        with pytest.raises(PluginDiscoveryError):
            load_plugin_module(result[0])

    def test_dotted_entry_point_imports_module(self, tmp_path: Path):
        _write_plugin(
            tmp_path,
            "skill",
            "dotted",
            manifest_extra={"entry_point": "json"},  # stdlib module — always there
        )
        result = discover_plugins(bundled_dirs=[tmp_path])
        module = load_plugin_module(result[0])
        assert hasattr(module, "loads")

    def test_dotted_entry_point_import_error_wraps(self, tmp_path: Path):
        _write_plugin(
            tmp_path,
            "skill",
            "broken",
            manifest_extra={"entry_point": "absolutely.not_a_module_zzz"},
        )
        result = discover_plugins(bundled_dirs=[tmp_path])
        with pytest.raises(PluginDiscoveryError):
            load_plugin_module(result[0])

    def test_filesystem_module_with_syntax_error_wraps(self, tmp_path: Path):
        _write_plugin(
            tmp_path,
            "skill",
            "syntax_bad",
            manifest_extra={"entry_point": "entry.py"},
            entry_module=dedent(
                """
                def broken(:
                    pass
                """
            ),
        )
        result = discover_plugins(bundled_dirs=[tmp_path])
        with pytest.raises(PluginDiscoveryError):
            load_plugin_module(result[0])


# ---------------------------------------------------------------------------
# Smoke
# ---------------------------------------------------------------------------


class TestPluginManifestDataclass:
    def test_manifest_path_property(self, tmp_path: Path):
        m = PluginManifest(name="x", kind="skill", root=tmp_path / "p", source=PluginSource.BUNDLED)
        assert m.manifest_path == tmp_path / "p" / "manifest.json"
