"""Tests for Gemini-CLI-parity improvements to sb chat REPL.

Covers:
  1. Custom TOML slash commands
  2. /vim toggle
  3. /copy clipboard
  4. /settings view
  5. /session branch (exposed)
  6. /session share export
  7. /directory workspace management
  8. /init project context generation
  9. .sbignore file exclusions
  10. /theme colour switching
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.integration]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_ctx(**kwargs):
    from brain.chat.commands.base import CommandContext

    ctx = MagicMock(spec=CommandContext)
    ctx.console = MagicMock()
    ctx.settings = MagicMock()
    ctx.settings.paths.vault = Path(tempfile.mkdtemp())
    ctx.event_log = MagicMock()
    ctx.session_store = MagicMock()
    ctx.harness = MagicMock()
    ctx.harness._thinking = MagicMock()
    ctx.harness._thinking.config.level.value = "low"
    ctx.harness.max_steps = 10
    ctx.harness.timeout_s = 60
    ctx.tools = MagicMock()
    ctx.compactor = MagicMock()
    ctx.auto_compact = False
    ctx.repl = None
    ctx.transport = None
    for k, v in kwargs.items():
        setattr(ctx, k, v)
    return ctx


def _make_state(**kwargs):
    from brain.chat.repl import ChatSessionState
    from brain.policies import PermissionMode

    state = ChatSessionState(
        session_id="test_session",
        web_mode="auto",
        top_k=5,
        show_citations=True,
        save_transcript=False,
    )
    state.provider_name = "anthropic"
    state.model = "claude-sonnet-4-6"
    state.permission_mode = PermissionMode.ASK
    for k, v in kwargs.items():
        setattr(state, k, v)
    return state


# ===========================================================================
# 1. Custom TOML slash commands
# ===========================================================================


class TestUserDefinedCommands:
    def test_parse_simple_toml(self, tmp_path):
        from brain.chat.commands.user_commands import _load_toml_with_multiline

        f = tmp_path / "cmd.toml"
        f.write_text('description = "My command"\nprompt = "Do {{args}}"')
        data = _load_toml_with_multiline(f)
        assert data["description"] == "My command"
        assert data["prompt"] == "Do {{args}}"

    def test_parse_triple_quoted_prompt(self, tmp_path):
        from brain.chat.commands.user_commands import _load_toml_with_multiline

        f = tmp_path / "cmd.toml"
        f.write_text('description = "Multi"\nprompt = """\nLine one\nLine two\n"""')
        data = _load_toml_with_multiline(f)
        assert "Line one" in data["prompt"]
        assert "Line two" in data["prompt"]

    def test_build_name_flat(self, tmp_path):
        from brain.chat.commands.user_commands import _build_name

        toml = tmp_path / "review.toml"
        toml.touch()
        assert _build_name(toml, tmp_path) == "review"

    def test_build_name_nested(self, tmp_path):
        from brain.chat.commands.user_commands import _build_name

        sub = tmp_path / "git"
        sub.mkdir()
        toml = sub / "commit.toml"
        toml.touch()
        assert _build_name(toml, tmp_path) == "git:commit"

    def test_build_name_spaces_become_hyphens(self, tmp_path):
        from brain.chat.commands.user_commands import _build_name

        toml = tmp_path / "my review.toml"
        toml.touch()
        name = _build_name(toml, tmp_path)
        assert " " not in name
        assert "-" in name

    def test_load_user_commands_from_dir(self, tmp_path):
        from brain.chat.commands.user_commands import load_user_commands

        cmd_dir = tmp_path / ".config" / "secondbrain" / "commands"
        cmd_dir.mkdir(parents=True)
        (cmd_dir / "plan.toml").write_text(
            'description = "Plan task"\nprompt = "Make a plan for: {{args}}"'
        )
        settings = MagicMock()

        with patch("pathlib.Path.home", return_value=tmp_path):
            cmds = load_user_commands(settings, cwd=tmp_path)

        assert len(cmds) == 1
        assert cmds[0].name == "plan"

    def test_args_substitution(self, tmp_path):
        from brain.chat.commands.user_commands import UserDefinedCommand

        cmd = UserDefinedCommand(
            name="test",
            prompt_template="Do {{args}} now",
            description="test",
            source=tmp_path / "test.toml",
        )
        ctx = _make_ctx()
        state = _make_state()
        ctx.repl = None  # no repl reference — should print error, not crash
        cmd.handle(["/test", "foo", "bar"], state, ctx)
        ctx.console.print.assert_called()

    def test_shell_expansion(self):
        from brain.chat.commands.user_commands import _expand_shell

        result = _expand_shell("Count: !{echo 42}")
        assert "42" in result

    def test_shell_expansion_error_does_not_raise(self):
        from brain.chat.commands.user_commands import _expand_shell

        result = _expand_shell("!{this_command_does_not_exist_xyz}")
        assert "shell-error" in result

    def test_no_prompt_key_skipped(self, tmp_path):
        from brain.chat.commands.user_commands import load_user_commands

        cmd_dir = tmp_path / ".config" / "secondbrain" / "commands"
        cmd_dir.mkdir(parents=True)
        (cmd_dir / "empty.toml").write_text('description = "no prompt here"')
        settings = MagicMock()

        with patch("pathlib.Path.home", return_value=tmp_path):
            cmds = load_user_commands(settings, cwd=tmp_path)

        assert len(cmds) == 0

    def test_project_scoped_commands(self, tmp_path):
        from brain.chat.commands.user_commands import load_user_commands

        cmd_dir = tmp_path / ".sb" / "commands"
        cmd_dir.mkdir(parents=True)
        (cmd_dir / "deploy.toml").write_text('description = "Deploy"\nprompt = "Deploy {{args}}"')
        settings = MagicMock()

        with patch("pathlib.Path.home", return_value=tmp_path / "home"):
            cmds = load_user_commands(settings, cwd=tmp_path)

        assert any(c.name == "deploy" for c in cmds)


# ===========================================================================
# 2. /vim toggle
# ===========================================================================


class TestVimCommand:
    def test_toggle_on(self):
        from brain.chat.commands.config import VimCommand

        cmd = VimCommand(_make_ctx())
        state = _make_state()
        state.vim_mode = False
        cmd.handle(["/vim", "on"], state, _make_ctx())
        assert state.vim_mode is True

    def test_toggle_off(self):
        from brain.chat.commands.config import VimCommand

        cmd = VimCommand(_make_ctx())
        state = _make_state()
        state.vim_mode = True
        cmd.handle(["/vim", "off"], state, _make_ctx())
        assert state.vim_mode is False

    def test_no_arg_toggles(self):
        from brain.chat.commands.config import VimCommand

        cmd = VimCommand(_make_ctx())
        state = _make_state()
        state.vim_mode = False
        cmd.handle(["/vim"], state, _make_ctx())
        assert state.vim_mode is True

    def test_invalid_arg_prints_usage(self):
        from brain.chat.commands.config import VimCommand

        ctx = _make_ctx()
        cmd = VimCommand(ctx)
        state = _make_state()
        state.vim_mode = False
        cmd.handle(["/vim", "bad"], state, ctx)
        ctx.console.print.assert_called()
        assert state.vim_mode is False  # unchanged

    def test_updates_pt_session_when_repl_available(self):
        from prompt_toolkit.enums import EditingMode

        from brain.chat.commands.config import VimCommand

        ctx = _make_ctx()
        mock_repl = MagicMock()
        mock_pt = MagicMock()
        mock_repl._pt_session = mock_pt
        ctx.repl = mock_repl

        cmd = VimCommand(ctx)
        state = _make_state()
        state.vim_mode = False
        cmd.handle(["/vim", "on"], state, ctx)
        assert mock_pt.editing_mode == EditingMode.VI


# ===========================================================================
# 3. /copy clipboard
# ===========================================================================


class TestCopyCommand:
    def test_copy_from_history(self):
        from brain.chat.commands.core import CopyCommand

        ctx = _make_ctx()
        cmd = CopyCommand(ctx)
        state = _make_state()
        state.history = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "Hi there, how can I help?"},
        ]
        state.last_turn_result = None

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            cmd.handle(["/copy"], state, ctx)

        ctx.console.print.assert_called()
        call_args = str(ctx.console.print.call_args)
        assert "Copied" in call_args or "clipboard" in call_args.lower()

    def test_no_history_warns(self):
        from brain.chat.commands.core import CopyCommand

        ctx = _make_ctx()
        cmd = CopyCommand(ctx)
        state = _make_state()
        state.history = []
        state.last_turn_result = None

        cmd.handle(["/copy"], state, ctx)
        ctx.console.print.assert_called()

    def test_falls_back_to_print_when_no_clipboard(self):
        from brain.chat.commands.core import CopyCommand

        ctx = _make_ctx()
        cmd = CopyCommand(ctx)
        state = _make_state()
        state.history = [{"role": "assistant", "content": "Some response text"}]
        state.last_turn_result = None

        with patch("subprocess.run", side_effect=FileNotFoundError):
            cmd.handle(["/copy"], state, ctx)

        ctx.console.print.assert_called()


# ===========================================================================
# 4. /settings view
# ===========================================================================


class TestSettingsCommand:
    def test_shows_all_settings(self):
        from brain.chat.commands.config import SettingsCommand
        from brain.policies import PermissionMode

        ctx = _make_ctx()
        cmd = SettingsCommand(ctx)
        state = _make_state()
        state.provider_name = "anthropic"
        state.model = "claude-opus-4-7"
        state.permission_mode = PermissionMode.ASK
        state.web_mode = "on"
        state.top_k = 12
        state.antahkarana_enabled = True

        cmd.handle(["/settings"], state, ctx)
        ctx.console.print.assert_called()

    def test_does_not_crash_on_missing_optional_state(self):
        from brain.chat.commands.config import SettingsCommand

        ctx = _make_ctx()
        cmd = SettingsCommand(ctx)
        state = _make_state()
        # vim_mode and workspace_dirs are new fields with defaults
        cmd.handle(["/settings"], state, ctx)
        ctx.console.print.assert_called()


# ===========================================================================
# 5. /session branch
# ===========================================================================


class TestSessionBranch:
    def test_branch_delegates_to_session_store(self):
        from brain.chat.commands.core import SessionCommand

        ctx = _make_ctx()
        ctx.session_store.branch_from_resume_point.return_value = {
            "session_id": "test_session_branch_abc123",
            "source_session_id": "test_session",
            "summary_text": "Discussed Python async patterns",
        }
        cmd = SessionCommand(ctx)
        state = _make_state()

        result = cmd.handle(["/session", "branch", "my-branch"], state, ctx)

        ctx.session_store.branch_from_resume_point.assert_called_once_with(
            "test_session", title="my-branch"
        )
        assert result is False

    def test_branch_error_is_handled(self):
        from brain.chat.commands.core import SessionCommand

        ctx = _make_ctx()
        ctx.session_store.branch_from_resume_point.side_effect = ValueError("no events")
        cmd = SessionCommand(ctx)
        state = _make_state()

        result = cmd.handle(["/session", "branch"], state, ctx)

        ctx.console.print.assert_called()
        assert result is False


# ===========================================================================
# 6. /session share
# ===========================================================================


class TestSessionShare:
    def test_share_md_prints_markdown(self):
        from brain.chat.commands.core import SessionCommand

        ctx = _make_ctx()
        cmd = SessionCommand(ctx)
        state = _make_state()
        state.history = [
            {"role": "user", "content": "Tell me about Python"},
            {"role": "assistant", "content": "Python is a language..."},
        ]

        with patch(
            "brain.chat.repl.ChatRepl._save_transcript_static", return_value=Path("/tmp/t.md")
        ):
            cmd.handle(["/session", "share", "--md"], state, ctx)

        calls = [str(c) for c in ctx.console.print.call_args_list]
        printed = " ".join(calls)
        assert "Python" in printed

    def test_share_without_flag_saves_file(self):
        from brain.chat.commands.core import SessionCommand

        ctx = _make_ctx()
        cmd = SessionCommand(ctx)
        state = _make_state()
        state.history = [{"role": "assistant", "content": "Hello!"}]

        with patch(
            "brain.chat.repl.ChatRepl._save_transcript_static", return_value=Path("/tmp/share.md")
        ) as mock_save:
            cmd.handle(["/session", "share"], state, ctx)

        mock_save.assert_called_once()

    def test_share_empty_session_warns(self):
        from brain.chat.commands.core import SessionCommand

        ctx = _make_ctx()
        cmd = SessionCommand(ctx)
        state = _make_state()
        state.history = []

        cmd.handle(["/session", "share"], state, ctx)
        ctx.console.print.assert_called()
        call_text = str(ctx.console.print.call_args_list[0])
        assert "empty" in call_text.lower() or "Nothing" in call_text


# ===========================================================================
# 7. /directory workspace management
# ===========================================================================


class TestDirectoryCommand:
    def test_add_valid_directory(self, tmp_path):
        from brain.chat.commands.config import DirectoryCommand

        ctx = _make_ctx()
        cmd = DirectoryCommand(ctx)
        state = _make_state()
        state.workspace_dirs = []

        cmd.handle(["/directory", "add", str(tmp_path)], state, ctx)
        assert str(tmp_path) in state.workspace_dirs

    def test_add_nonexistent_path_errors(self):
        from brain.chat.commands.config import DirectoryCommand

        ctx = _make_ctx()
        cmd = DirectoryCommand(ctx)
        state = _make_state()
        state.workspace_dirs = []

        cmd.handle(["/directory", "add", "/does/not/exist/xyz"], state, ctx)
        assert len(state.workspace_dirs) == 0

    def test_list_shows_dirs(self, tmp_path):
        from brain.chat.commands.config import DirectoryCommand

        ctx = _make_ctx()
        cmd = DirectoryCommand(ctx)
        state = _make_state()
        state.workspace_dirs = [str(tmp_path)]

        cmd.handle(["/directory", "list"], state, ctx)
        ctx.console.print.assert_called()

    def test_remove_directory(self, tmp_path):
        from brain.chat.commands.config import DirectoryCommand

        ctx = _make_ctx()
        cmd = DirectoryCommand(ctx)
        state = _make_state()
        state.workspace_dirs = [str(tmp_path)]

        cmd.handle(["/directory", "remove", str(tmp_path)], state, ctx)
        assert str(tmp_path) not in state.workspace_dirs

    def test_clear_removes_all(self, tmp_path):
        from brain.chat.commands.config import DirectoryCommand

        ctx = _make_ctx()
        cmd = DirectoryCommand(ctx)
        state = _make_state()
        state.workspace_dirs = [str(tmp_path), "/some/other"]

        cmd.handle(["/directory", "clear"], state, ctx)
        assert state.workspace_dirs == []

    def test_no_duplicate_add(self, tmp_path):
        from brain.chat.commands.config import DirectoryCommand

        ctx = _make_ctx()
        cmd = DirectoryCommand(ctx)
        state = _make_state()
        state.workspace_dirs = [str(tmp_path)]

        cmd.handle(["/directory", "add", str(tmp_path)], state, ctx)
        assert state.workspace_dirs.count(str(tmp_path)) == 1


# ===========================================================================
# 8. /init project context generation
# ===========================================================================


class TestInitCommand:
    def test_generates_claude_md(self, tmp_path):
        from brain.chat.commands.init_cmd import InitCommand

        ctx = _make_ctx()
        cmd = InitCommand(ctx)
        state = _make_state()

        # Create a minimal Python project
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "myapp"')
        (tmp_path / "Makefile").write_text("test:\n\tpytest")

        with patch("pathlib.Path.cwd", return_value=tmp_path):
            cmd.handle(["/init"], state, ctx)

        target = tmp_path / "CLAUDE.md"
        assert target.exists()
        content = target.read_text()
        assert "Python" in content or "myapp" in content

    def test_respects_existing_file_without_force(self, tmp_path):
        from brain.chat.commands.init_cmd import InitCommand

        ctx = _make_ctx()
        cmd = InitCommand(ctx)
        state = _make_state()

        existing = tmp_path / "CLAUDE.md"
        existing.write_text("# My existing guide")

        with patch("pathlib.Path.cwd", return_value=tmp_path):
            cmd.handle(["/init"], state, ctx)

        # Should warn, not overwrite
        assert existing.read_text() == "# My existing guide"
        ctx.console.print.assert_called()

    def test_force_overwrites(self, tmp_path):
        from brain.chat.commands.init_cmd import InitCommand

        ctx = _make_ctx()
        cmd = InitCommand(ctx)
        state = _make_state()

        existing = tmp_path / "CLAUDE.md"
        existing.write_text("old content")

        with patch("pathlib.Path.cwd", return_value=tmp_path):
            cmd.handle(["/init", "--force"], state, ctx)

        new_content = existing.read_text()
        assert new_content != "old content"

    def test_detect_nodejs_project(self, tmp_path):
        from brain.chat.commands.init_cmd import _detect_project_info

        (tmp_path / "package.json").write_text('{"name": "myapp", "main": "index.js"}')
        info = _detect_project_info(tmp_path)
        assert info["lang"] == "TypeScript/JavaScript"
        assert info["name"] == "myapp"


# ===========================================================================
# 9. .sbignore file exclusions
# ===========================================================================


class TestSbIgnore:
    def test_load_from_sbignore_file(self, tmp_path):
        from brain.chat.commands.core import load_sbignore

        ignore_file = tmp_path / ".sbignore"
        ignore_file.write_text("*.log\nnode_modules\n# comment\n__pycache__")

        patterns = load_sbignore(tmp_path)
        assert "*.log" in patterns
        assert "node_modules" in patterns
        assert "__pycache__" in patterns
        assert "# comment" not in patterns

    def test_load_from_dot_sb_ignore(self, tmp_path):
        from brain.chat.commands.core import load_sbignore

        sb_dir = tmp_path / ".sb"
        sb_dir.mkdir()
        (sb_dir / "ignore").write_text("*.tmp\n")

        patterns = load_sbignore(tmp_path)
        assert "*.tmp" in patterns

    def test_empty_if_no_file(self, tmp_path):
        from brain.chat.commands.core import load_sbignore

        patterns = load_sbignore(tmp_path)
        assert patterns == []

    def test_is_sbignored_matches_name(self):
        from brain.chat.commands.core import is_sbignored

        assert is_sbignored(Path("app.log"), ["*.log"]) is True
        assert is_sbignored(Path("app.py"), ["*.log"]) is False

    def test_is_sbignored_matches_exact(self):
        from brain.chat.commands.core import is_sbignored

        assert is_sbignored(Path("node_modules"), ["node_modules"]) is True

    def test_ingest_skips_sbignored_path(self, tmp_path):
        from brain.chat.commands.core import IngestCommand
        from brain.policies import PermissionMode

        ctx = _make_ctx()
        cmd = IngestCommand(ctx)
        state = _make_state()
        state.permission_mode = PermissionMode.AUTO_EDIT

        (tmp_path / ".sbignore").write_text("*.log")
        target = tmp_path / "app.log"
        target.touch()

        with patch("brain.chat.commands.core.load_sbignore", return_value=["*.log"]):
            cmd.handle(["/ingest", str(target)], state, ctx)

        ctx.tools.run.assert_not_called()


# ===========================================================================
# 10. /theme colour switching
# ===========================================================================


class TestThemeCommand:
    def test_list_themes_when_no_arg(self):
        from brain.chat.commands.config import ThemeCommand

        ctx = _make_ctx()
        cmd = ThemeCommand(ctx)
        state = _make_state()

        cmd.handle(["/theme"], state, ctx)
        ctx.console.print.assert_called()

    def test_set_known_theme(self):
        from brain.chat.commands.config import ThemeCommand

        ctx = _make_ctx()
        # ctx.console.push_theme is a MagicMock — won't raise
        cmd = ThemeCommand(ctx)
        state = _make_state()
        state.theme = "default"

        cmd.handle(["/theme", "monokai"], state, ctx)
        assert state.theme == "monokai"

    def test_unknown_theme_errors(self):
        from brain.chat.commands.config import ThemeCommand

        ctx = _make_ctx()
        cmd = ThemeCommand(ctx)
        state = _make_state()
        state.theme = "default"

        cmd.handle(["/theme", "unknownxyz"], state, ctx)
        ctx.console.print.assert_called()
        assert state.theme == "default"  # unchanged

    def test_all_presets_are_defined(self):
        from brain.chat.commands.config import _THEMES

        for name in ["default", "dark", "monokai", "solarized"]:
            assert name in _THEMES


# ===========================================================================
# ChatSessionState new fields
# ===========================================================================


class TestChatSessionStateNewFields:
    def test_vim_mode_defaults_false(self):
        from brain.chat.repl import ChatSessionState

        state = ChatSessionState(
            session_id="s",
            web_mode="auto",
            top_k=5,
            show_citations=True,
            save_transcript=False,
        )
        assert state.vim_mode is False

    def test_workspace_dirs_defaults_empty(self):
        from brain.chat.repl import ChatSessionState

        state = ChatSessionState(
            session_id="s",
            web_mode="auto",
            top_k=5,
            show_citations=True,
            save_transcript=False,
        )
        assert state.workspace_dirs == []

    def test_theme_defaults_to_default(self):
        from brain.chat.repl import ChatSessionState

        state = ChatSessionState(
            session_id="s",
            web_mode="auto",
            top_k=5,
            show_citations=True,
            save_transcript=False,
        )
        assert state.theme == "default"

    def test_workspace_dirs_independent_per_instance(self):
        from brain.chat.repl import ChatSessionState

        s1 = ChatSessionState(
            session_id="s1",
            web_mode="auto",
            top_k=5,
            show_citations=True,
            save_transcript=False,
        )
        s2 = ChatSessionState(
            session_id="s2",
            web_mode="auto",
            top_k=5,
            show_citations=True,
            save_transcript=False,
        )
        s1.workspace_dirs.append("/foo")
        assert s2.workspace_dirs == []
