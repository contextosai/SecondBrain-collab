"""Single source of truth for slash commands across kernel surfaces.

SecondBrain ships several command-line-like surfaces — the CLI
(``sb …``), the chat REPL, the kernel ``agent chat`` loop, the
gateway adapters that bridge into Slack/Telegram/etc., and the
plugin SDK. Each one currently maintains its own list of recognised
slash commands. They drift. A command that exists in the CLI gets
forgotten in the chat REPL; the Telegram menu shows a stale alias.

:class:`CommandRegistry` is one ordered catalog those surfaces can
share. A surface registers the commands it owns, and every consumer
asks the registry for the same things:

* enumeration filtered by scope or category (CLI surface wants
  everything; gateway adapters typically want only ``session``
  commands; admin tooling wants ``admin`` ones);
* prefix completion for autocompletion / Telegram menu hints;
* dispatch: parse ``"/cmd a b c"`` → resolve alias → invoke the
  handler with the parsed arg list.

The registry deliberately stays out of how commands are *executed*.
It hands the handler back, and the calling surface decides whether
to run it synchronously, await it, hand the result to a renderer,
etc. That keeps the registry usable from sync CLI code and async
chat surfaces without coupling them.

Conflict detection is strict. A name collides with both other names
and other commands' aliases. A second registration that would shadow
an existing entry raises :class:`CommandConflictError` so the
surface owner sees the problem at startup, not as a silent override
in production.
"""

from __future__ import annotations

import shlex
import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Iterable

__all__ = [
    "CommandConflictError",
    "CommandDef",
    "CommandNotFound",
    "CommandRegistry",
    "CommandScope",
    "ParsedCommand",
]


# ---------------------------------------------------------------------------
# Enums + data
# ---------------------------------------------------------------------------


class CommandScope(str, Enum):
    """Where a command is allowed to run."""

    SESSION = "session"
    """Per-chat / per-REPL session commands (``/clear``, ``/help``)."""

    GLOBAL = "global"
    """Process-wide commands (``/quit``, ``/reload``)."""

    ADMIN = "admin"
    """Privileged / dangerous commands — usually hidden by default."""


# Handler is intentionally broad: surfaces decide whether to await
# the return value, render it, or treat it as opaque. The registry
# only routes.
CommandHandler = Callable[[list[str]], Any]


@dataclass(slots=True)
class CommandDef:
    """One slash command definition."""

    name: str
    """Canonical name without leading slash. Must be unique."""

    summary: str = ""
    """One-line description for help surfaces. Keep < 80 chars."""

    category: str = "general"
    """Free-form grouping (used for help layout, telegram menus, etc.)."""

    aliases: tuple[str, ...] = ()
    """Alternate names. Must not collide with existing names or aliases."""

    args_hint: str = ""
    """Display-only hint like ``"<message>"`` or ``"[--force]"``."""

    scope: CommandScope = CommandScope.SESSION
    handler: CommandHandler | None = None
    """Optional callable. If absent, surfaces own the dispatch."""

    hidden: bool = False
    """Hide from default listings (but still dispatchable). Useful
    for deprecated aliases or admin-only entries."""

    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class ParsedCommand:
    """Outcome of :meth:`CommandRegistry.parse`."""

    name: str
    """Resolved canonical name (alias already collapsed)."""

    args: list[str]
    """Positional args as tokens (shlex-split for quoting)."""

    raw: str
    """The original input line."""

    def __repr__(self) -> str:
        return f"ParsedCommand({self.name!r}, args={self.args!r})"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class CommandConflictError(ValueError):
    """A registration would shadow an existing name or alias."""


class CommandNotFound(KeyError):
    """Lookup / dispatch for an unknown command."""


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class CommandRegistry:
    """Ordered, conflict-checked catalog of slash commands."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._defs: dict[str, CommandDef] = {}
        # alias → canonical name
        self._alias_map: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(self, command: CommandDef) -> None:
        """Add *command* to the catalog.

        Raises :class:`CommandConflictError` when ``command.name`` or
        any of its aliases collides with an existing name or alias.
        """

        name = self._normalize(command.name)
        if not name:
            raise ValueError("CommandDef.name must be non-empty")

        with self._lock:
            if name in self._defs:
                raise CommandConflictError(f"command {name!r} already registered")
            if name in self._alias_map:
                owner = self._alias_map[name]
                raise CommandConflictError(
                    f"command name {name!r} collides with alias of {owner!r}"
                )

            normalized_aliases: list[str] = []
            for alias in command.aliases:
                a = self._normalize(alias)
                if not a:
                    continue
                if a == name:
                    continue  # silently skip self-alias
                if a in self._defs:
                    raise CommandConflictError(
                        f"alias {a!r} for {name!r} collides with command {a!r}"
                    )
                if a in self._alias_map:
                    owner = self._alias_map[a]
                    raise CommandConflictError(
                        f"alias {a!r} for {name!r} already aliased to {owner!r}"
                    )
                normalized_aliases.append(a)

            # Store with normalised name + aliases so lookups are case-stable.
            stored = CommandDef(
                name=name,
                summary=command.summary,
                category=command.category,
                aliases=tuple(normalized_aliases),
                args_hint=command.args_hint,
                scope=command.scope,
                handler=command.handler,
                hidden=command.hidden,
                metadata=dict(command.metadata),
            )
            self._defs[name] = stored
            for a in normalized_aliases:
                self._alias_map[a] = name

    def unregister(self, name: str) -> bool:
        """Drop a command (and its aliases). Returns True if removed."""

        name = self._normalize(name)
        with self._lock:
            cmd = self._defs.pop(name, None)
            if cmd is None:
                return False
            for a in cmd.aliases:
                self._alias_map.pop(a, None)
            return True

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def get(self, name: str) -> CommandDef | None:
        """Return the command for *name* (or any of its aliases)."""

        name = self._normalize(name)
        with self._lock:
            cmd = self._defs.get(name)
            if cmd is not None:
                return cmd
            canonical = self._alias_map.get(name)
            return self._defs.get(canonical) if canonical else None

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        return self.get(name) is not None

    def list(
        self,
        *,
        category: str | None = None,
        scope: CommandScope | None = None,
        include_hidden: bool = False,
    ) -> list[CommandDef]:
        """Return commands matching the optional filters, sorted by name."""

        with self._lock:
            results = list(self._defs.values())
        if category is not None:
            results = [c for c in results if c.category == category]
        if scope is not None:
            results = [c for c in results if c.scope == scope]
        if not include_hidden:
            results = [c for c in results if not c.hidden]
        results.sort(key=lambda c: c.name)
        return results

    def search(self, prefix: str) -> list[CommandDef]:
        """Return commands whose canonical name or any alias starts
        with *prefix*. Case-insensitive. Hidden commands included so
        autocompletion still works on them when the user types far
        enough to be specific."""

        prefix = self._normalize(prefix)
        if not prefix:
            return []
        with self._lock:
            seen: dict[str, CommandDef] = {}
            for name, cmd in self._defs.items():
                if name.startswith(prefix):
                    seen[name] = cmd
            for alias, canonical in self._alias_map.items():
                if alias.startswith(prefix):
                    cmd = self._defs.get(canonical)
                    if cmd is not None:
                        seen[canonical] = cmd
        return sorted(seen.values(), key=lambda c: c.name)

    # ------------------------------------------------------------------
    # Parsing + dispatch
    # ------------------------------------------------------------------

    def parse(self, line: str) -> ParsedCommand:
        """Parse a ``"/cmd a 'b c' d"`` line.

        The leading ``/`` is optional. ``shlex`` is used for arg
        splitting so quoted multi-word arguments work as expected.
        Resolves aliases to the canonical name. Raises
        :class:`CommandNotFound` when the command is unknown.
        """

        stripped = (line or "").strip()
        if not stripped:
            raise CommandNotFound("empty command line")
        if stripped.startswith("/"):
            stripped = stripped[1:].lstrip()
        try:
            tokens = shlex.split(stripped)
        except ValueError as exc:
            # Unbalanced quotes etc. — preserve the user's original
            # message in the error to help them fix it.
            raise CommandNotFound(f"could not parse command line: {exc}") from exc
        if not tokens:
            raise CommandNotFound("empty command line")
        raw_name = tokens[0]
        cmd = self.get(raw_name)
        if cmd is None:
            raise CommandNotFound(raw_name)
        return ParsedCommand(name=cmd.name, args=tokens[1:], raw=line)

    def dispatch(self, line: str) -> Any:
        """Parse + invoke the handler. Returns whatever the handler returns.

        Raises :class:`CommandNotFound` if unknown, or :class:`RuntimeError`
        if the command has no registered handler (surfaces that need to
        own dispatch themselves should call :meth:`parse` instead).
        """

        parsed = self.parse(line)
        cmd = self._defs[parsed.name]
        if cmd.handler is None:
            raise RuntimeError(f"command {cmd.name!r} has no handler registered with this registry")
        return cmd.handler(parsed.args)

    # ------------------------------------------------------------------
    # Bulk
    # ------------------------------------------------------------------

    def extend(self, commands: Iterable[CommandDef]) -> None:
        """Register multiple commands; first conflict raises."""

        for c in commands:
            self.register(c)

    def __len__(self) -> int:
        with self._lock:
            return len(self._defs)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize(name: str) -> str:
        """Lowercase + strip — slash commands are case-insensitive."""

        return (name or "").strip().lower()
