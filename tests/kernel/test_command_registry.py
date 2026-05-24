"""Tests for brain.kernel.command_registry."""

from __future__ import annotations

import pytest

from brain.kernel.command_registry import (
    CommandConflictError,
    CommandDef,
    CommandNotFound,
    CommandRegistry,
    CommandScope,
    ParsedCommand,
)


# ---------------------------------------------------------------------------
# Registration + validation
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_register_basic(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help", summary="show help"))
        assert "help" in reg
        assert len(reg) == 1

    def test_empty_name_rejected(self):
        reg = CommandRegistry()
        with pytest.raises(ValueError):
            reg.register(CommandDef(name=""))
        with pytest.raises(ValueError):
            reg.register(CommandDef(name="  "))

    def test_normalises_case(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="Reset"))
        assert "reset" in reg
        assert "RESET" in reg
        assert reg.get("reset").name == "reset"  # canonical lowercase

    def test_duplicate_name_rejected(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help"))
        with pytest.raises(CommandConflictError):
            reg.register(CommandDef(name="help"))

    def test_name_collides_with_existing_alias(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help", aliases=("h",)))
        with pytest.raises(CommandConflictError):
            reg.register(CommandDef(name="h"))

    def test_alias_collides_with_existing_name(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="quit"))
        with pytest.raises(CommandConflictError):
            reg.register(CommandDef(name="exit", aliases=("quit",)))

    def test_alias_collides_with_other_alias(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help", aliases=("h",)))
        with pytest.raises(CommandConflictError):
            reg.register(CommandDef(name="history", aliases=("h",)))

    def test_alias_equal_to_own_name_silently_skipped(self):
        reg = CommandRegistry()
        # Self-aliases are pointless but shouldn't raise.
        reg.register(CommandDef(name="help", aliases=("help",)))
        cmd = reg.get("help")
        assert cmd.aliases == ()

    def test_empty_alias_ignored(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="cmd", aliases=("", "  ", "c")))
        assert reg.get("cmd").aliases == ("c",)

    def test_extend_bulk_register(self):
        reg = CommandRegistry()
        reg.extend(
            [
                CommandDef(name="a"),
                CommandDef(name="b"),
                CommandDef(name="c"),
            ]
        )
        assert len(reg) == 3


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------


class TestLookup:
    def test_get_by_name(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="quit"))
        assert reg.get("quit").name == "quit"

    def test_get_by_alias_returns_canonical(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="quit", aliases=("q", "exit")))
        assert reg.get("q").name == "quit"
        assert reg.get("exit").name == "quit"

    def test_get_unknown_returns_none(self):
        reg = CommandRegistry()
        assert reg.get("nope") is None

    def test_contains_only_string(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="cmd"))
        assert "cmd" in reg
        assert 42 not in reg  # type: ignore[operator]


# ---------------------------------------------------------------------------
# list() filtering
# ---------------------------------------------------------------------------


class TestList:
    def _populated(self) -> CommandRegistry:
        reg = CommandRegistry()
        reg.extend(
            [
                CommandDef(name="help", category="meta", scope=CommandScope.SESSION),
                CommandDef(name="quit", category="meta", scope=CommandScope.GLOBAL),
                CommandDef(name="ingest", category="vault", scope=CommandScope.SESSION),
                CommandDef(
                    name="purge",
                    category="vault",
                    scope=CommandScope.ADMIN,
                    hidden=True,
                ),
            ]
        )
        return reg

    def test_list_all_excludes_hidden(self):
        reg = self._populated()
        names = [c.name for c in reg.list()]
        assert "purge" not in names

    def test_list_include_hidden(self):
        reg = self._populated()
        names = [c.name for c in reg.list(include_hidden=True)]
        assert "purge" in names

    def test_list_by_category(self):
        reg = self._populated()
        names = [c.name for c in reg.list(category="vault")]
        # purge is hidden; only ingest visible by default.
        assert names == ["ingest"]

    def test_list_by_scope(self):
        reg = self._populated()
        names = [c.name for c in reg.list(scope=CommandScope.GLOBAL)]
        assert names == ["quit"]

    def test_list_category_and_scope(self):
        reg = self._populated()
        names = [
            c.name
            for c in reg.list(category="vault", scope=CommandScope.ADMIN, include_hidden=True)
        ]
        assert names == ["purge"]

    def test_list_sorted_by_name(self):
        reg = CommandRegistry()
        reg.extend([CommandDef(name="z"), CommandDef(name="a"), CommandDef(name="m")])
        assert [c.name for c in reg.list()] == ["a", "m", "z"]


# ---------------------------------------------------------------------------
# search()
# ---------------------------------------------------------------------------


class TestSearch:
    def test_prefix_match_on_name(self):
        reg = CommandRegistry()
        reg.extend(
            [
                CommandDef(name="help"),
                CommandDef(name="history"),
                CommandDef(name="quit"),
            ]
        )
        names = [c.name for c in reg.search("h")]
        assert names == ["help", "history"]

    def test_prefix_match_on_alias(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="quit", aliases=("q",)))
        names = [c.name for c in reg.search("q")]
        # Both "quit" and the alias "q" route to "quit" — dedup.
        assert names == ["quit"]

    def test_case_insensitive(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="reset"))
        assert [c.name for c in reg.search("RES")] == ["reset"]

    def test_empty_prefix_returns_empty(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="x"))
        assert reg.search("") == []
        assert reg.search("   ") == []

    def test_includes_hidden(self):
        # Hidden commands still autocomplete once the user types enough.
        reg = CommandRegistry()
        reg.register(CommandDef(name="purge", hidden=True))
        assert [c.name for c in reg.search("pur")] == ["purge"]


# ---------------------------------------------------------------------------
# parse + dispatch
# ---------------------------------------------------------------------------


class TestParseDispatch:
    def test_parse_basic(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help"))
        parsed = reg.parse("/help")
        assert isinstance(parsed, ParsedCommand)
        assert parsed.name == "help"
        assert parsed.args == []
        assert parsed.raw == "/help"

    def test_parse_without_leading_slash(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help"))
        parsed = reg.parse("help")
        assert parsed.name == "help"

    def test_parse_with_args(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="say"))
        parsed = reg.parse("/say hello world")
        assert parsed.args == ["hello", "world"]

    def test_parse_respects_quoting(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="say"))
        parsed = reg.parse("/say 'hello, world' final")
        assert parsed.args == ["hello, world", "final"]

    def test_parse_resolves_alias_to_canonical(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="quit", aliases=("q",)))
        parsed = reg.parse("/q now")
        assert parsed.name == "quit"
        assert parsed.args == ["now"]

    def test_parse_unknown_raises(self):
        reg = CommandRegistry()
        with pytest.raises(CommandNotFound):
            reg.parse("/nope")

    def test_parse_empty_line_raises(self):
        reg = CommandRegistry()
        with pytest.raises(CommandNotFound):
            reg.parse("")
        with pytest.raises(CommandNotFound):
            reg.parse("/")

    def test_parse_unbalanced_quotes_raises(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="say"))
        with pytest.raises(CommandNotFound):
            reg.parse("/say 'open quote")

    def test_dispatch_calls_handler_with_args(self):
        captured: list[list[str]] = []

        def handler(args: list[str]) -> str:
            captured.append(args)
            return "ok"

        reg = CommandRegistry()
        reg.register(CommandDef(name="say", handler=handler))
        result = reg.dispatch("/say hi there")
        assert result == "ok"
        assert captured == [["hi", "there"]]

    def test_dispatch_without_handler_raises(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="surface-owned"))
        with pytest.raises(RuntimeError):
            reg.dispatch("/surface-owned")


# ---------------------------------------------------------------------------
# Unregister
# ---------------------------------------------------------------------------


class TestUnregister:
    def test_unregister_removes_name_and_aliases(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help", aliases=("h", "?")))
        assert reg.unregister("help") is True
        assert "help" not in reg
        assert "h" not in reg
        assert "?" not in reg

    def test_unregister_unknown_returns_false(self):
        reg = CommandRegistry()
        assert reg.unregister("never-registered") is False

    def test_unregister_then_reregister(self):
        reg = CommandRegistry()
        reg.register(CommandDef(name="help"))
        reg.unregister("help")
        reg.register(CommandDef(name="help", summary="v2"))
        assert reg.get("help").summary == "v2"
