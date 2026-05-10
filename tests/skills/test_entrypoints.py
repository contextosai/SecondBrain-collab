"""Tests for brain.skills.entrypoints — plugin discovery via entry points."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


from brain.skills.entrypoints import (
    _ENTRY_POINT_GROUP,
    get_plugin_skill_roots,
    list_installed_plugins,
)
from brain.skills.discovery import resolve_skill_roots


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_ep(name: str, value, dist_name: str = "some-package"):
    """Build a mock entry point that .load() returns *value*."""
    ep = MagicMock()
    ep.name = name
    ep.load.return_value = value
    dist = MagicMock()
    dist.name = dist_name
    ep.dist = dist
    return ep


# ---------------------------------------------------------------------------
# get_plugin_skill_roots
# ---------------------------------------------------------------------------


class TestGetPluginSkillRoots:
    def test_returns_list_when_no_plugins(self):
        with patch("importlib.metadata.entry_points", return_value=[]):
            roots = get_plugin_skill_roots()
        assert isinstance(roots, list)
        assert roots == []

    def test_accepts_path_value(self, tmp_path):
        ep = _make_ep("my-skill", tmp_path)
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            roots = get_plugin_skill_roots()
        assert tmp_path.resolve() in roots

    def test_accepts_string_value(self, tmp_path):
        ep = _make_ep("my-skill", str(tmp_path))
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            roots = get_plugin_skill_roots()
        assert tmp_path.resolve() in roots

    def test_accepts_object_with_skill_dir(self, tmp_path):
        obj = MagicMock()
        obj.SKILL_DIR = tmp_path
        ep = _make_ep("my-skill", obj)
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            roots = get_plugin_skill_roots()
        assert tmp_path.resolve() in roots

    def test_skips_nonexistent_path(self, tmp_path):
        missing = tmp_path / "does_not_exist"
        ep = _make_ep("bad-skill", missing)
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            roots = get_plugin_skill_roots()
        assert roots == []

    def test_skips_unsupported_value_type(self):
        ep = _make_ep("bad-skill", 42)  # int — not supported
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            roots = get_plugin_skill_roots()
        assert roots == []

    def test_skips_entry_point_that_raises_on_load(self):
        ep = MagicMock()
        ep.name = "broken-skill"
        ep.load.side_effect = ImportError("missing dependency")
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            roots = get_plugin_skill_roots()
        assert roots == []

    def test_handles_entry_points_exception(self):
        with patch("importlib.metadata.entry_points", side_effect=RuntimeError("oops")):
            roots = get_plugin_skill_roots()
        assert roots == []

    def test_multiple_plugins(self, tmp_path):
        dir_a = tmp_path / "a"
        dir_b = tmp_path / "b"
        dir_a.mkdir()
        dir_b.mkdir()
        eps = [_make_ep("skill-a", dir_a), _make_ep("skill-b", dir_b)]
        with patch("importlib.metadata.entry_points", return_value=eps):
            roots = get_plugin_skill_roots()
        assert dir_a.resolve() in roots
        assert dir_b.resolve() in roots
        assert len(roots) == 2

    def test_entry_point_group_constant(self):
        assert _ENTRY_POINT_GROUP == "brain.skills"


# ---------------------------------------------------------------------------
# list_installed_plugins
# ---------------------------------------------------------------------------


class TestListInstalledPlugins:
    def test_returns_empty_when_no_plugins(self):
        with patch("importlib.metadata.entry_points", return_value=[]):
            plugins = list_installed_plugins()
        assert plugins == []

    def test_ok_plugin_has_required_keys(self, tmp_path):
        ep = _make_ep("my-skill", tmp_path, dist_name="my-package")
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            plugins = list_installed_plugins()
        assert len(plugins) == 1
        p = plugins[0]
        assert "skill_name" in p
        assert "package" in p
        assert "root" in p
        assert "ok" in p
        assert "error" in p

    def test_ok_plugin_values(self, tmp_path):
        ep = _make_ep("cool-skill", tmp_path, dist_name="my-package")
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            plugins = list_installed_plugins()
        p = plugins[0]
        assert p["skill_name"] == "cool-skill"
        assert p["package"] == "my-package"
        assert p["ok"] is True
        assert p["error"] is None
        assert p["root"] == str(tmp_path.resolve())

    def test_missing_path_plugin(self, tmp_path):
        missing = tmp_path / "missing_dir"
        ep = _make_ep("broken-skill", missing)
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            plugins = list_installed_plugins()
        p = plugins[0]
        assert p["ok"] is False
        assert p["error"] == "path does not exist"

    def test_load_error_plugin(self):
        ep = MagicMock()
        ep.name = "broken"
        ep.load.side_effect = ImportError("missing dep")
        dist = MagicMock()
        dist.name = "some-pkg"
        ep.dist = dist
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            plugins = list_installed_plugins()
        p = plugins[0]
        assert p["ok"] is False
        assert "missing dep" in p["error"]

    def test_unsupported_type_plugin(self):
        ep = _make_ep("weird-skill", 999)
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            plugins = list_installed_plugins()
        p = plugins[0]
        assert p["ok"] is False
        assert "unsupported" in p["error"]

    def test_multiple_plugins(self, tmp_path):
        dir_a = tmp_path / "a"
        dir_b = tmp_path / "b"
        dir_a.mkdir()
        dir_b.mkdir()
        eps = [_make_ep("skill-a", dir_a), _make_ep("skill-b", dir_b)]
        with patch("importlib.metadata.entry_points", return_value=eps):
            plugins = list_installed_plugins()
        names = {p["skill_name"] for p in plugins}
        assert names == {"skill-a", "skill-b"}
        assert all(p["ok"] for p in plugins)

    def test_handles_entry_points_exception(self):
        with patch("importlib.metadata.entry_points", side_effect=RuntimeError("fail")):
            plugins = list_installed_plugins()
        assert plugins == []


# ---------------------------------------------------------------------------
# resolve_skill_roots integration
# ---------------------------------------------------------------------------


class TestResolveSkillRootsPluginIntegration:
    def test_include_plugins_false_does_not_call_entrypoints(self, tmp_path):
        root = tmp_path / "skills"
        root.mkdir()
        with patch("brain.skills.entrypoints.get_plugin_skill_roots") as mock_ep:
            result = resolve_skill_roots([root], include_plugins=False)
        mock_ep.assert_not_called()
        assert root.resolve() in result

    def test_include_plugins_true_extends_roots(self, tmp_path):
        local_root = tmp_path / "local_skills"
        plugin_root = tmp_path / "plugin_skills"
        local_root.mkdir()
        plugin_root.mkdir()

        ep = _make_ep("external-skill", plugin_root)
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            result = resolve_skill_roots([local_root], include_plugins=True)

        assert local_root.resolve() in result
        assert plugin_root.resolve() in result

    def test_deduplication_of_plugin_roots(self, tmp_path):
        root = tmp_path / "shared"
        root.mkdir()
        # Same dir registered twice (as local root AND plugin)
        ep = _make_ep("dup-skill", root)
        with patch("importlib.metadata.entry_points", return_value=[ep]):
            result = resolve_skill_roots([root], include_plugins=True)
        assert result.count(root.resolve()) == 1

    def test_default_roots_when_none_provided(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with patch("importlib.metadata.entry_points", return_value=[]):
            result = resolve_skill_roots(None, include_plugins=True)
        # Should include cwd/skills
        assert (tmp_path / "skills").resolve() in result

    def test_plugin_failure_does_not_break_resolve(self, tmp_path):
        local_root = tmp_path / "local"
        local_root.mkdir()
        with patch(
            "brain.skills.entrypoints.get_plugin_skill_roots", side_effect=RuntimeError("fail")
        ):
            # resolve_skill_roots silently swallows errors
            result = resolve_skill_roots([local_root], include_plugins=True)
        assert local_root.resolve() in result
