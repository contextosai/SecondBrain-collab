"""Tests for bridge session persistence and skill injection.

Covers:
- ``brain.superpowers.sessions.SessionStore`` CRUD + metadata semantics
- ``brain.superpowers.skill_inject.inject_skills`` placement at
  provider-native paths
- ClaudeBridge and CodexBridge wiring for ``session_name`` + ``skills``
  (subprocess mocked; no real CLI required)
- ``sb superpowers sessions list|show|reset|clear`` CLI surface
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from brain.superpowers.sessions import (
    SessionRecord,
    SessionStore,
    _safe_path_component,
    allocate_workdir,
)
from brain.superpowers.skill_inject import (
    inject_skills,
    provider_skills_dir,
)

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> SessionStore:
    return SessionStore(db_path=tmp_path / "sessions.db")


@pytest.fixture
def skills_root(tmp_path: Path) -> Path:
    """Build a minimal skills root with two skills for injection tests."""
    root = tmp_path / "skills"
    for name, body in [
        ("cool-skill", "This is the body of cool-skill."),
        ("other", "This is the body of other."),
    ]:
        skill_dir = root / name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Test skill '{name}'\nversion: 1.0.0\n---\n\n# {name}\n\n{body}\n",  # noqa: E501
            encoding="utf-8",
        )
        (skill_dir / "extra.md").write_text(f"Extra for {name}", encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# SessionStore
# ---------------------------------------------------------------------------


class TestSessionStore:
    def test_get_missing_returns_none(self, store: SessionStore):
        assert store.get("claude", "does-not-exist") is None

    def test_upsert_inserts_then_updates(self, store: SessionStore):
        r1 = store.upsert(
            SessionRecord(
                bridge="claude",
                name="alpha",
                session_id="sid-1",
                work_dir="/tmp/alpha",
                metadata={"model": "opus"},
            )
        )
        assert r1.session_id == "sid-1"
        assert r1.work_dir == "/tmp/alpha"
        assert r1.metadata == {"model": "opus"}

        # Second upsert: metadata merges, session_id updates
        r2 = store.upsert(
            SessionRecord(
                bridge="claude",
                name="alpha",
                session_id="sid-2",
                work_dir="/tmp/alpha",
                metadata={"permission_mode": "plan"},
            )
        )
        assert r2.session_id == "sid-2"
        assert r2.metadata == {"model": "opus", "permission_mode": "plan"}
        assert r2.created_at == r1.created_at  # preserved
        assert r2.last_used_at >= r1.last_used_at

    def test_touch_updates_fields_without_losing_others(self, store: SessionStore):
        store.upsert(
            SessionRecord(
                bridge="codex",
                name="beta",
                session_id="sid-a",
                work_dir="/tmp/beta",
                metadata={"model": "o1"},
            )
        )
        touched = store.touch("codex", "beta", session_id="sid-b")
        assert touched.session_id == "sid-b"
        assert touched.work_dir == "/tmp/beta"
        assert touched.metadata == {"model": "o1"}

    def test_touch_creates_if_missing(self, store: SessionStore):
        touched = store.touch("claude", "fresh", session_id="x")
        assert touched.session_id == "x"
        assert store.get("claude", "fresh") is not None

    def test_list_filters_by_bridge(self, store: SessionStore):
        store.upsert(SessionRecord(bridge="claude", name="a"))
        store.upsert(SessionRecord(bridge="codex", name="b"))
        store.upsert(SessionRecord(bridge="claude", name="c"))
        all_rows = store.list()
        assert {r.name for r in all_rows} == {"a", "b", "c"}
        claude_rows = store.list(bridge="claude")
        assert {r.name for r in claude_rows} == {"a", "c"}

    def test_delete_returns_true_when_removed(self, store: SessionStore):
        store.upsert(SessionRecord(bridge="claude", name="zap"))
        assert store.delete("claude", "zap") is True
        assert store.delete("claude", "zap") is False

    def test_clear_filters_by_bridge(self, store: SessionStore):
        store.upsert(SessionRecord(bridge="claude", name="a"))
        store.upsert(SessionRecord(bridge="codex", name="b"))
        removed = store.clear(bridge="claude")
        assert removed == 1
        assert len(store.list()) == 1

    def test_clear_all(self, store: SessionStore):
        store.upsert(SessionRecord(bridge="claude", name="a"))
        store.upsert(SessionRecord(bridge="codex", name="b"))
        assert store.clear() == 2
        assert store.list() == []

    def test_metadata_roundtrips_json(self, store: SessionStore):
        store.upsert(
            SessionRecord(
                bridge="claude",
                name="json-round",
                metadata={"nested": {"x": [1, 2, 3]}, "flag": True},
            )
        )
        r = store.get("claude", "json-round")
        assert r is not None
        assert r.metadata == {"nested": {"x": [1, 2, 3]}, "flag": True}


class TestWorkdirAllocation:
    def test_allocate_workdir_is_stable(self, tmp_path: Path):
        root = tmp_path / "wd"
        a = allocate_workdir("claude", "foo", root=root)
        b = allocate_workdir("claude", "foo", root=root)
        assert a == b
        assert a.is_dir()

    def test_allocate_workdir_sanitizes(self, tmp_path: Path):
        root = tmp_path / "wd"
        allocated = allocate_workdir("claude", "has/slash and space", root=root)
        assert "/" not in allocated.name
        assert allocated.is_dir()

    def test_safe_path_component_fallback(self):
        assert _safe_path_component("") == "session"
        assert _safe_path_component("!!!") == "session"
        assert _safe_path_component("ok-name_1.0") == "ok-name_1.0"


# ---------------------------------------------------------------------------
# Skill injection
# ---------------------------------------------------------------------------


class TestSkillInjection:
    def test_provider_skills_dir_claude(self, tmp_path: Path):
        assert provider_skills_dir("claude", tmp_path) == tmp_path / ".claude" / "skills"

    def test_provider_skills_dir_codex(self, tmp_path: Path):
        assert provider_skills_dir("codex", tmp_path) == tmp_path / ".codex" / "skills"

    def test_provider_skills_dir_unknown_falls_back(self, tmp_path: Path):
        assert provider_skills_dir("hermes", tmp_path) == tmp_path / ".agent_context" / "skills"

    def test_inject_skills_copies_bundle(self, tmp_path: Path, skills_root: Path):
        from brain.skills.registry import SkillRegistry

        registry = SkillRegistry()
        registry.refresh([skills_root])
        workdir = tmp_path / "wd"
        workdir.mkdir()

        result = inject_skills(
            ["cool-skill"],
            provider="claude",
            workdir=workdir,
            registry=registry,
        )
        assert result.ok is True
        assert result.injected == ["cool-skill"]
        assert result.missing == []
        dest = workdir / ".claude" / "skills" / "cool-skill"
        assert (dest / "SKILL.md").exists()
        assert (dest / "extra.md").exists()
        assert "body of cool-skill" in (dest / "SKILL.md").read_text(encoding="utf-8")

    def test_inject_skills_reports_missing(self, tmp_path: Path, skills_root: Path):
        from brain.skills.registry import SkillRegistry

        registry = SkillRegistry()
        registry.refresh([skills_root])
        workdir = tmp_path / "wd"
        workdir.mkdir()
        result = inject_skills(
            ["cool-skill", "not-here"],
            provider="codex",
            workdir=workdir,
            registry=registry,
        )
        assert result.injected == ["cool-skill"]
        assert result.missing == ["not-here"]
        assert result.ok is False

    def test_inject_skills_empty_list_is_noop(self, tmp_path: Path):
        result = inject_skills([], provider="claude", workdir=tmp_path)
        assert result.requested == []
        assert result.injected == []
        assert result.destination_root is None

    def test_inject_overwrites_stale_bundle(self, tmp_path: Path, skills_root: Path):
        from brain.skills.registry import SkillRegistry

        registry = SkillRegistry()
        registry.refresh([skills_root])
        workdir = tmp_path / "wd"
        workdir.mkdir()
        # Pre-seed a stale skill folder
        stale_dir = workdir / ".claude" / "skills" / "cool-skill"
        stale_dir.mkdir(parents=True)
        (stale_dir / "stale.md").write_text("old", encoding="utf-8")

        inject_skills(["cool-skill"], provider="claude", workdir=workdir, registry=registry)
        # Stale file gone, fresh bundle in place
        assert not (stale_dir / "stale.md").exists()
        assert (stale_dir / "SKILL.md").exists()


# ---------------------------------------------------------------------------
# ClaudeBridge — session + skill wiring
# ---------------------------------------------------------------------------


class TestClaudeBridgeSessionWiring:
    def test_no_session_means_no_session_persistence_flag(self, tmp_path: Path):
        from brain.superpowers.claude_bridge import ClaudeBridge

        captured_cmd: list[str] = []

        def fake_run(cmd, *args, **kwargs):
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = (
                json.dumps(
                    {
                        "type": "system",
                        "subtype": "init",
                        "session_id": "cc-sid-xyz",
                        "model": "claude-opus",
                    }
                )
                + "\n"
            )
            proc.stderr = ""
            return proc

        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            bridge = ClaudeBridge()
            bridge.run("hi")

        assert "--no-session-persistence" in captured_cmd
        assert "--resume" not in captured_cmd

    def test_session_name_first_turn_persists_session_id(self, tmp_path: Path, monkeypatch):
        from brain.superpowers.claude_bridge import ClaudeBridge

        monkeypatch.setenv("SB_SUPERPOWERS_WORKDIR_ROOT", str(tmp_path / "wdroot"))
        store = SessionStore(db_path=tmp_path / "s.db")
        captured_cmd: list[str] = []

        def fake_run(cmd, *args, **kwargs):
            captured_cmd.clear()
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = (
                json.dumps(
                    {
                        "type": "system",
                        "subtype": "init",
                        "session_id": "cc-sid-1",
                        "model": "opus",
                    }
                )
                + "\n"
            )
            proc.stderr = ""
            return proc

        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            bridge = ClaudeBridge(session_store=store)
            result = bridge.run("hi", session_name="my-sess")

        # First turn: should NOT include --resume, should NOT include --no-session-persistence
        assert "--resume" not in captured_cmd
        assert "--no-session-persistence" not in captured_cmd
        # workdir wired into --add-dir
        assert any("my-sess" in arg for arg in captured_cmd), captured_cmd
        assert result.session is not None
        assert result.session.session_id == "cc-sid-1"
        assert result.session.name == "my-sess"
        # DB persisted
        stored = store.get("claude", "my-sess")
        assert stored is not None
        assert stored.session_id == "cc-sid-1"

    def test_session_name_second_turn_resumes(self, tmp_path: Path, monkeypatch):
        from brain.superpowers.claude_bridge import ClaudeBridge

        monkeypatch.setenv("SB_SUPERPOWERS_WORKDIR_ROOT", str(tmp_path / "wdroot"))
        store = SessionStore(db_path=tmp_path / "s.db")
        store.upsert(
            SessionRecord(
                bridge="claude",
                name="already",
                session_id="pre-existing-sid",
                work_dir=str(tmp_path / "already-wd"),
            )
        )
        Path(tmp_path / "already-wd").mkdir(exist_ok=True)

        captured_cmd: list[str] = []

        def fake_run(cmd, *args, **kwargs):
            captured_cmd.clear()
            captured_cmd.extend(cmd)
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = (
                json.dumps(
                    {
                        "type": "system",
                        "subtype": "init",
                        "session_id": "pre-existing-sid",
                    }
                )
                + "\n"
            )
            proc.stderr = ""
            return proc

        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            bridge = ClaudeBridge(session_store=store)
            result = bridge.run("turn 2", session_name="already")

        assert "--resume" in captured_cmd
        idx = captured_cmd.index("--resume")
        assert captured_cmd[idx + 1] == "pre-existing-sid"
        assert result.session is not None
        assert result.session.session_id == "pre-existing-sid"

    def test_skills_injected_under_claude_path(
        self, tmp_path: Path, monkeypatch, skills_root: Path
    ):
        from brain.superpowers.claude_bridge import ClaudeBridge

        monkeypatch.setenv("SB_SUPERPOWERS_WORKDIR_ROOT", str(tmp_path / "wdroot"))

        # Patch resolve_skill_roots globally so inject_skills sees our test root
        with (
            patch("shutil.which", return_value="/usr/bin/claude"),
            patch(
                "brain.superpowers.skill_inject.resolve_skill_roots",
                return_value=[skills_root],
            ),
            patch("subprocess.run") as run_mock,
        ):
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = (
                json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}) + "\n"
            )
            proc.stderr = ""
            run_mock.return_value = proc

            bridge = ClaudeBridge(session_store=SessionStore(db_path=tmp_path / "s.db"))
            result = bridge.run("go", session_name="skilled", skills=["cool-skill"])

        assert result.skill_injection is not None
        assert result.skill_injection.injected == ["cool-skill"]
        skill_md = Path(result.session.work_dir) / ".claude" / "skills" / "cool-skill" / "SKILL.md"
        assert skill_md.exists()


# ---------------------------------------------------------------------------
# CodexBridge — session + skill wiring
# ---------------------------------------------------------------------------


class TestCodexBridgeSessionWiring:
    def test_no_session_keeps_ephemeral(self, tmp_path: Path):
        from brain.superpowers.codex_bridge import CodexBridge

        captured_cmd: list[str] = []
        captured_env: dict[str, str] = {}

        def fake_run(cmd, *args, **kwargs):
            captured_cmd.extend(cmd)
            captured_env.update(kwargs.get("env") or {})
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = ""
            proc.stderr = ""
            return proc

        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            bridge = CodexBridge()
            bridge.run("hi")

        assert "--ephemeral" in captured_cmd
        assert "CODEX_HOME" not in captured_env or captured_env.get("CODEX_HOME") != str(tmp_path)

    def test_session_name_drops_ephemeral_and_pins_codex_home(self, tmp_path: Path, monkeypatch):
        from brain.superpowers.codex_bridge import CodexBridge

        monkeypatch.setenv("SB_SUPERPOWERS_WORKDIR_ROOT", str(tmp_path / "wdroot"))
        store = SessionStore(db_path=tmp_path / "s.db")
        captured_cmd: list[str] = []
        captured_env: dict[str, str] = {}

        def fake_run(cmd, *args, **kwargs):
            captured_cmd.clear()
            captured_env.clear()
            captured_cmd.extend(cmd)
            captured_env.update(kwargs.get("env") or {})
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = json.dumps({"session_id": "codex-sid-99"}) + "\n"
            proc.stderr = ""
            return proc

        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch("subprocess.run", side_effect=fake_run),
        ):
            bridge = CodexBridge(session_store=store)
            result = bridge.run("hi", session_name="cx-one")

        assert "--ephemeral" not in captured_cmd
        assert "CODEX_HOME" in captured_env
        assert captured_env["CODEX_HOME"].endswith(".codex_home")
        assert result.session is not None
        assert result.session.session_id == "codex-sid-99"
        stored = store.get("codex", "cx-one")
        assert stored is not None
        assert stored.session_id == "codex-sid-99"

    def test_skills_injected_under_codex_path(self, tmp_path: Path, monkeypatch, skills_root: Path):
        from brain.superpowers.codex_bridge import CodexBridge

        monkeypatch.setenv("SB_SUPERPOWERS_WORKDIR_ROOT", str(tmp_path / "wdroot"))

        with (
            patch("shutil.which", return_value="/usr/bin/codex"),
            patch(
                "brain.superpowers.skill_inject.resolve_skill_roots",
                return_value=[skills_root],
            ),
            patch("subprocess.run") as run_mock,
        ):
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = ""
            proc.stderr = ""
            run_mock.return_value = proc

            bridge = CodexBridge(session_store=SessionStore(db_path=tmp_path / "s.db"))
            result = bridge.run("go", session_name="cx-sk", skills=["other", "cool-skill"])

        assert result.skill_injection is not None
        assert set(result.skill_injection.injected) == {"other", "cool-skill"}
        for name in ("other", "cool-skill"):
            assert (
                Path(result.session.work_dir) / ".codex" / "skills" / name / "SKILL.md"
            ).exists()


# ---------------------------------------------------------------------------
# CLI — sb superpowers sessions list|show|reset|clear
# ---------------------------------------------------------------------------


class TestSessionsCLI:
    @pytest.fixture
    def cli_app(self, tmp_path: Path, monkeypatch):
        # Point the sessions DB and workdir root to tmp_path for isolation
        monkeypatch.setenv("SB_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("SB_SUPERPOWERS_WORKDIR_ROOT", str(tmp_path / "wd"))
        # Ensure a fresh store is used by forcing default_db resolution
        import typer

        from brain.cli import superpowers_cmd

        app = typer.Typer()
        superpowers_cmd.register_superpowers(app)
        return app

    def test_list_empty(self, cli_app):
        runner = CliRunner()
        result = runner.invoke(cli_app, ["sessions", "list"])
        assert result.exit_code == 0, result.output
        assert "No sessions" in result.output

    def test_list_shows_records(self, cli_app, tmp_path: Path, monkeypatch):
        # Seed a record via the same store the CLI will open
        store = SessionStore()
        store.upsert(
            SessionRecord(
                bridge="claude",
                name="alpha",
                session_id="sid-A",
                work_dir="/tmp/alpha",
            )
        )
        runner = CliRunner()
        result = runner.invoke(cli_app, ["sessions", "list", "--json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output.strip())
        assert any(r["name"] == "alpha" and r["session_id"] == "sid-A" for r in payload)

    def test_show_missing(self, cli_app):
        runner = CliRunner()
        result = runner.invoke(cli_app, ["sessions", "show", "claude", "ghost"])
        assert result.exit_code == 1

    def test_reset_removes(self, cli_app):
        SessionStore().upsert(SessionRecord(bridge="codex", name="zap", session_id="z"))
        runner = CliRunner()
        result = runner.invoke(cli_app, ["sessions", "reset", "codex", "zap"])
        assert result.exit_code == 0
        assert SessionStore().get("codex", "zap") is None

    def test_clear_with_yes_flag_skips_prompt(self, cli_app):
        SessionStore().upsert(SessionRecord(bridge="claude", name="a"))
        SessionStore().upsert(SessionRecord(bridge="claude", name="b"))
        runner = CliRunner()
        result = runner.invoke(cli_app, ["sessions", "clear", "-b", "claude", "-y"])
        assert result.exit_code == 0
        assert SessionStore().list(bridge="claude") == []
