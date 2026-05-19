"""Central catalog of named :class:`AgentDefinition` instances.

The runner's handoff layer expects a name-indexed registry it can look
up at runtime. Threading a plain dict everywhere is fine for small
graphs; once you have a handful of agents and several entry points
(CLI, daemon, workflow node), a shared registry that everyone reaches
into is easier to maintain.

The registry is intentionally minimal:

* :meth:`register` — add or replace a definition; raises on accidental
  override unless ``allow_replace=True``
* :meth:`get` / ``__getitem__`` — lookup with a clear error on miss
* :meth:`all` / :meth:`names` / ``__iter__`` — enumerate
* :meth:`unregister` — remove
* :meth:`snapshot` / :meth:`load` — serialise the *names + metadata* so
  config files can persist registry shape (definitions themselves are
  not serialised because instructions/hooks/tools are usually code, not
  data)

A module-level :func:`get_default_agent_registry` returns a process-wide
singleton convenient for "register once at import time, look up
everywhere" patterns.

Example::

    from brain.kernel.agent_registry import (
        AgentRegistry,
        get_default_agent_registry,
    )

    registry = get_default_agent_registry()
    registry.register(research_agent)
    registry.register(billing_agent)

    # In the runner:
    result = await Runner.run(
        triage,
        "I need a refund",
        model_call_fn=model,
        agent_registry=registry.all(),
    )
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from brain.kernel.agent_definition import AgentDefinition

__all__ = ["AgentRegistry", "AgentRegistryError", "get_default_agent_registry"]


class AgentRegistryError(KeyError):
    """Raised on missing/duplicate registry operations."""


@dataclass
class AgentRegistry:
    """A name-indexed catalog of :class:`AgentDefinition` instances."""

    _agents: dict[str, AgentDefinition] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(self, agent: AgentDefinition, *, allow_replace: bool = False) -> None:
        if not agent.name:
            raise AgentRegistryError("AgentDefinition must have a non-empty name")
        if not allow_replace and agent.name in self._agents:
            raise AgentRegistryError(
                f"agent {agent.name!r} already registered (pass allow_replace=True to override)"
            )
        self._agents[agent.name] = agent

    def unregister(self, name: str) -> AgentDefinition:
        try:
            return self._agents.pop(name)
        except KeyError as exc:
            raise AgentRegistryError(f"no agent named {name!r}") from exc

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------

    def get(self, name: str, default: AgentDefinition | None = None) -> AgentDefinition | None:
        return self._agents.get(name, default)

    def require(self, name: str) -> AgentDefinition:
        try:
            return self._agents[name]
        except KeyError as exc:
            raise AgentRegistryError(f"no agent named {name!r}") from exc

    def __getitem__(self, name: str) -> AgentDefinition:
        return self.require(name)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._agents

    def __len__(self) -> int:
        return len(self._agents)

    def __iter__(self) -> Iterator[str]:
        return iter(self._agents)

    # ------------------------------------------------------------------
    # Enumeration
    # ------------------------------------------------------------------

    def names(self) -> list[str]:
        return sorted(self._agents.keys())

    def all(self) -> dict[str, AgentDefinition]:
        """Return a copy of the underlying name→agent mapping."""
        return dict(self._agents)

    def clear(self) -> None:
        self._agents.clear()

    # ------------------------------------------------------------------
    # Bulk operations
    # ------------------------------------------------------------------

    def register_many(
        self, agents: Iterable[AgentDefinition], *, allow_replace: bool = False
    ) -> None:
        for a in agents:
            self.register(a, allow_replace=allow_replace)

    # ------------------------------------------------------------------
    # Serialisation (shape only)
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-friendly snapshot of names + metadata.

        Instructions, tools, hooks, and guardrails are *not* included
        because they're typically code references. Use this for config
        manifests that capture registry shape, not full state.
        """
        return {
            "agents": [
                {
                    "name": agent.name,
                    "description": agent.description,
                    "model": agent.model,
                    "tool_count": len(agent.tools),
                    "handoff_count": len(agent.handoffs),
                    "metadata": dict(agent.metadata),
                }
                for agent in self._agents.values()
            ]
        }


# ---------------------------------------------------------------------------
# Default process-wide singleton
# ---------------------------------------------------------------------------


_default: AgentRegistry | None = None


def get_default_agent_registry() -> AgentRegistry:
    """Return the process-wide default :class:`AgentRegistry`.

    Lazily constructed on first access. Useful for "register once at
    import time, look up everywhere" wiring.
    """
    global _default
    if _default is None:
        _default = AgentRegistry()
    return _default
