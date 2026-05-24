"""Tests for brain.kernel.profile_home."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.kernel.profile_home import (
    DEFAULT_PROFILE,
    KernelHome,
    current_kernel_home,
    set_current_kernel_home,
)


# ---------------------------------------------------------------------------
# Resolution precedence
# ---------------------------------------------------------------------------


class TestResolution:
    def test_root_override_wins(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "custom")
        assert home.root == (tmp_path / "custom").resolve()

    def test_sb_home_env_beats_xdg(self, tmp_path: Path):
        env = {
            "SB_HOME": str(tmp_path / "sbhome"),
            "XDG_DATA_HOME": str(tmp_path / "xdg"),
            "HOME": str(tmp_path / "ignored"),
        }
        home = KernelHome.resolve(env=env)
        assert home.root == (tmp_path / "sbhome").resolve()

    def test_secondbrain_home_env_alias(self, tmp_path: Path):
        env = {
            "SECONDBRAIN_HOME": str(tmp_path / "alt"),
            "HOME": str(tmp_path / "ignored"),
        }
        home = KernelHome.resolve(env=env)
        assert home.root == (tmp_path / "alt").resolve()

    def test_xdg_data_home_beats_home(self, tmp_path: Path):
        env = {
            "XDG_DATA_HOME": str(tmp_path / "xdg"),
            "HOME": str(tmp_path / "myhome"),
        }
        home = KernelHome.resolve(env=env)
        assert home.root == (tmp_path / "xdg" / "secondbrain").resolve()

    def test_home_fallback(self, tmp_path: Path):
        env = {"HOME": str(tmp_path / "myhome")}
        home = KernelHome.resolve(env=env)
        assert home.root == (tmp_path / "myhome" / ".secondbrain").resolve()

    def test_userprofile_fallback_on_windows_style(self, tmp_path: Path):
        env = {"USERPROFILE": str(tmp_path / "userprof")}
        home = KernelHome.resolve(env=env)
        # USERPROFILE used when HOME absent.
        assert ".secondbrain" in str(home.root)
        assert str(tmp_path / "userprof") in str(home.root)

    def test_root_override_expanduser(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        home = KernelHome.resolve(root_override="~/manual")
        assert home.root == (tmp_path / "manual").resolve()


# ---------------------------------------------------------------------------
# Profile namespacing
# ---------------------------------------------------------------------------


class TestProfiles:
    def test_default_profile_no_child_segment(self, tmp_path: Path):
        home = KernelHome.resolve(profile=None, root_override=tmp_path)
        assert home.profile == DEFAULT_PROFILE
        assert home.root == tmp_path.resolve()

    def test_empty_profile_treated_as_default(self, tmp_path: Path):
        home = KernelHome.resolve(profile="   ", root_override=tmp_path)
        assert home.profile == DEFAULT_PROFILE
        assert home.root == tmp_path.resolve()

    def test_named_profile_adds_child(self, tmp_path: Path):
        home = KernelHome.resolve(profile="work", root_override=tmp_path)
        assert home.profile == "work"
        assert home.root == (tmp_path / "work").resolve()

    def test_path_traversal_rejected(self, tmp_path: Path):
        for bad in ("../escape", "../../etc", "foo/bar", ".", ".."):
            with pytest.raises(ValueError):
                KernelHome.resolve(profile=bad, root_override=tmp_path)

    def test_null_byte_rejected(self, tmp_path: Path):
        with pytest.raises(ValueError):
            KernelHome.resolve(profile="evil\x00name", root_override=tmp_path)


# ---------------------------------------------------------------------------
# Subpaths
# ---------------------------------------------------------------------------


class TestSubpaths:
    def test_canonical_subdirs(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        assert home.state_dir == home.root / "state"
        assert home.cache_dir == home.root / "cache"
        assert home.logs_dir == home.root / "logs"
        assert home.sessions_dir == home.root / "sessions"
        assert home.plugins_dir == home.root / "plugins"

    def test_subpath_does_not_register(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        path = home.subpath("memory", "vectors")
        assert path == home.root / "memory" / "vectors"
        # Not in extras — subpath is read-only.
        assert "memory" not in home.extras

    def test_with_subpath_registers_in_extras(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        new = home.with_subpath("vectors", "memory", "vectors")
        assert "vectors" in new.extras
        assert new.extras["vectors"] == new.root / "memory" / "vectors"
        # Original is unchanged (frozen + new instance).
        assert "vectors" not in home.extras

    def test_with_subpath_default_to_root_child(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        new = home.with_subpath("scratch")
        assert new.extras["scratch"] == new.root / "scratch"

    def test_with_subpath_empty_name_rejected(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        with pytest.raises(ValueError):
            home.with_subpath("", "foo")


# ---------------------------------------------------------------------------
# ensure()
# ---------------------------------------------------------------------------


class TestEnsure:
    def test_creates_all_canonical_dirs(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        home.ensure()
        for d in (
            home.root,
            home.state_dir,
            home.cache_dir,
            home.logs_dir,
            home.sessions_dir,
            home.plugins_dir,
        ):
            assert d.is_dir()

    def test_idempotent(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        home.ensure()
        home.ensure()  # second call must not raise
        assert home.root.is_dir()

    def test_creates_extras_too(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        home = home.with_subpath("extra", "deeply", "nested")
        home.ensure()
        assert home.extras["extra"].is_dir()

    def test_returns_self_for_chaining(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        assert home.ensure() is home


# ---------------------------------------------------------------------------
# Process-wide singleton
# ---------------------------------------------------------------------------


class TestProcessSingleton:
    def setup_method(self):
        set_current_kernel_home(None)  # reset

    def teardown_method(self):
        set_current_kernel_home(None)

    def test_first_call_resolves_from_env(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("SB_HOME", str(tmp_path / "auto"))
        home = current_kernel_home()
        assert home.root == (tmp_path / "auto").resolve()

    def test_set_then_get(self, tmp_path: Path):
        explicit = KernelHome.resolve(root_override=tmp_path / "explicit")
        set_current_kernel_home(explicit)
        assert current_kernel_home() is explicit

    def test_set_none_re_resolves(self, tmp_path: Path, monkeypatch):
        first = KernelHome.resolve(root_override=tmp_path / "a")
        set_current_kernel_home(first)
        assert current_kernel_home() is first
        set_current_kernel_home(None)
        monkeypatch.setenv("SB_HOME", str(tmp_path / "b"))
        assert current_kernel_home().root == (tmp_path / "b").resolve()


# ---------------------------------------------------------------------------
# Frozen semantics
# ---------------------------------------------------------------------------


class TestFrozen:
    def test_root_attribute_immutable(self, tmp_path: Path):
        home = KernelHome.resolve(root_override=tmp_path / "p")
        with pytest.raises(Exception):
            home.root = tmp_path  # type: ignore[misc]
