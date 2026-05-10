"""Versioned prompt registry for brain.patterns agents.

Every pattern ships with its core prompts registered here.  External code can
override or extend them, enabling A/B testing and prompt versioning without
touching pattern internals.

Quick start::

    from brain.patterns.prompts import PromptTemplate, registry, prompt

    # Define a versioned prompt
    @prompt(name="my_agent.system", version="1.0")
    def my_system_prompt(tool_names: str = "") -> str:
        return f"You are a helpful assistant. Tools: {tool_names}"

    # Render it
    text = registry.render("my_agent.system", tool_names="search, fetch")

    # Override an existing pattern prompt
    registry.override("react.system", "2.0",
        "You are a ReAct agent (v2). Tools: {tool_names}")

    # List all registered prompts
    for entry in registry.list():
        print(entry.name, entry.version)

    # Diff two versions
    diff = registry.diff("react.system", "1.0", "2.0")
    print(diff)
"""

from __future__ import annotations

import difflib
import re
import textwrap
from dataclasses import dataclass, field
from typing import Any, Callable

__all__ = [
    "PromptTemplate",
    "PromptEntry",
    "PromptRegistry",
    "registry",
    "prompt",
    "render",
]


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class PromptTemplate:
    """A versioned, parameterized prompt string.

    Parameters in the template use Python ``str.format_map`` syntax:
    ``{tool_names}``, ``{context}``, etc.

    Args:
        name: Dot-separated logical name, e.g. ``"react.system"``.
        version: Semver-style string, e.g. ``"1.0"`` or ``"1.2.3"``.
        template: The prompt text (may contain ``{param}`` placeholders).
        description: Optional human-readable description of this prompt.
        tags: Optional list of labels (``["react", "system"]``).
    """

    name: str
    version: str
    template: str
    description: str = ""
    tags: list[str] = field(default_factory=list)

    def render(self, **kwargs: Any) -> str:
        """Render the template by substituting keyword arguments.

        Unknown keys in ``kwargs`` are silently ignored.  Missing placeholders
        that have no default produce a ``KeyError``.

        Args:
            **kwargs: Values for ``{placeholder}`` slots in the template.

        Returns:
            Rendered string.
        """

        # Use a safe mapping that leaves missing keys as-is
        class _SafeMap(dict):
            def __missing__(self, key: str) -> str:
                return "{" + key + "}"

        return self.template.format_map(_SafeMap(**kwargs))

    def diff(self, other: "PromptTemplate") -> str:
        """Return a unified diff between this template and ``other``.

        Args:
            other: Another :class:`PromptTemplate` (typically a newer version).

        Returns:
            Unified diff string (empty string if identical).
        """
        a_lines = self.template.splitlines(keepends=True)
        b_lines = other.template.splitlines(keepends=True)
        result = list(
            difflib.unified_diff(
                a_lines,
                b_lines,
                fromfile=f"{self.name}@{self.version}",
                tofile=f"{other.name}@{other.version}",
            )
        )
        return "".join(result)

    def placeholders(self) -> list[str]:
        """Return the list of ``{placeholder}`` names in the template.

        Returns:
            Sorted list of unique placeholder names.
        """
        return sorted(set(re.findall(r"\{(\w+)\}", self.template)))

    def __repr__(self) -> str:  # pragma: no cover
        return f"PromptTemplate(name={self.name!r}, version={self.version!r})"


@dataclass
class PromptEntry:
    """A registry entry — name + all registered versions."""

    name: str
    versions: dict[str, PromptTemplate] = field(default_factory=dict)
    active_version: str = ""

    @property
    def active(self) -> PromptTemplate:
        """The currently active template for this name."""
        return self.versions[self.active_version]

    def version(self) -> str:
        return self.active_version


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class PromptRegistry:
    """Central registry for versioned prompt templates.

    All patterns register their core prompts here at import time so that
    external code can override them without modifying pattern source files.

    Thread-safety: reads are safe; concurrent writes should be serialised by
    the caller (not needed for the typical startup-then-read usage pattern).
    """

    def __init__(self) -> None:
        self._entries: dict[str, PromptEntry] = {}

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(
        self,
        name: str,
        version: str,
        template: str,
        *,
        description: str = "",
        tags: list[str] | None = None,
        activate: bool = True,
    ) -> PromptTemplate:
        """Register a prompt template.

        Args:
            name: Logical name (e.g. ``"react.system"``).
            version: Version string (e.g. ``"1.0"``).
            template: Prompt text with optional ``{placeholder}`` slots.
            description: Human-readable purpose description.
            tags: Optional labels.
            activate: If ``True`` (default), set this version as active.

        Returns:
            The registered :class:`PromptTemplate`.

        Raises:
            ValueError: If the same name + version is already registered.
        """
        pt = PromptTemplate(
            name=name,
            version=version,
            template=textwrap.dedent(template).strip(),
            description=description,
            tags=list(tags or []),
        )
        if name not in self._entries:
            self._entries[name] = PromptEntry(name=name)
        entry = self._entries[name]
        if version in entry.versions:
            raise ValueError(f"Prompt {name!r}@{version!r} already registered. Use override().")
        entry.versions[version] = pt
        if activate or not entry.active_version:
            entry.active_version = version
        return pt

    def override(
        self,
        name: str,
        version: str,
        template: str,
        *,
        description: str = "",
        tags: list[str] | None = None,
        activate: bool = True,
    ) -> PromptTemplate:
        """Register a new version of an existing prompt (or a brand-new one).

        Unlike :meth:`register`, this never raises on duplicate name+version —
        it replaces the existing template for that version.

        Args:
            name: Logical name (e.g. ``"react.system"``).
            version: Version string.
            template: New prompt text.
            description: Human-readable purpose.
            tags: Optional labels.
            activate: If ``True`` (default), make this version active.

        Returns:
            The new :class:`PromptTemplate`.
        """
        pt = PromptTemplate(
            name=name,
            version=version,
            template=textwrap.dedent(template).strip(),
            description=description,
            tags=list(tags or []),
        )
        if name not in self._entries:
            self._entries[name] = PromptEntry(name=name)
        entry = self._entries[name]
        entry.versions[version] = pt
        if activate:
            entry.active_version = version
        return pt

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    def get(self, name: str, version: str | None = None) -> PromptTemplate:
        """Return a :class:`PromptTemplate` by name and optional version.

        Args:
            name: Logical name.
            version: Specific version; if ``None`` returns the active version.

        Returns:
            :class:`PromptTemplate` instance.

        Raises:
            KeyError: If the name (or version) is not found.
        """
        if name not in self._entries:
            raise KeyError(f"No prompt registered as {name!r}")
        entry = self._entries[name]
        ver = version or entry.active_version
        if ver not in entry.versions:
            raise KeyError(f"No version {ver!r} for prompt {name!r}")
        return entry.versions[ver]

    def render(self, prompt_name: str, version: str | None = None, **kwargs: Any) -> str:
        """Retrieve and render a prompt template.

        Args:
            prompt_name: Logical name.
            version: Specific version; if ``None`` uses the active version.
            **kwargs: Values for ``{placeholder}`` slots (may include ``name``).

        Returns:
            Rendered prompt string.
        """
        return self.get(prompt_name, version).render(**kwargs)

    def activate(self, name: str, version: str) -> None:
        """Set the active version for a prompt name.

        Args:
            name: Logical name.
            version: Version to activate.

        Raises:
            KeyError: If name or version is not registered.
        """
        entry = self._entries.get(name)
        if entry is None:
            raise KeyError(f"No prompt registered as {name!r}")
        if version not in entry.versions:
            raise KeyError(f"No version {version!r} for prompt {name!r}")
        entry.active_version = version

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------

    def list(self, tag: str | None = None) -> list[PromptEntry]:
        """List all registered prompt entries.

        Args:
            tag: If given, filter to entries whose active template has this tag.

        Returns:
            List of :class:`PromptEntry` objects.
        """
        entries = list(self._entries.values())
        if tag:
            entries = [e for e in entries if tag in e.active.tags]
        return entries

    def versions(self, name: str) -> list[str]:
        """Return all registered versions for a prompt name.

        Args:
            name: Logical name.

        Returns:
            List of version strings in registration order.
        """
        if name not in self._entries:
            raise KeyError(f"No prompt registered as {name!r}")
        return list(self._entries[name].versions.keys())

    def diff(self, name: str, version_a: str, version_b: str) -> str:
        """Return a unified diff between two versions of a prompt.

        Args:
            name: Logical name.
            version_a: Earlier version.
            version_b: Later version.

        Returns:
            Unified diff string (empty if identical).
        """
        a = self.get(name, version_a)
        b = self.get(name, version_b)
        return a.diff(b)

    def names(self) -> list[str]:
        """Return all registered prompt names."""
        return list(self._entries.keys())

    def __contains__(self, name: str) -> bool:
        return name in self._entries

    def __len__(self) -> int:
        return len(self._entries)


# ---------------------------------------------------------------------------
# Global registry instance
# ---------------------------------------------------------------------------

registry = PromptRegistry()


# ---------------------------------------------------------------------------
# @prompt decorator
# ---------------------------------------------------------------------------


def prompt(
    name: str,
    version: str = "1.0",
    *,
    description: str = "",
    tags: list[str] | None = None,
    activate: bool = True,
) -> Callable[[Callable[..., str]], PromptTemplate]:
    """Decorator that registers a function's return value as a prompt template.

    The decorated function is called **once** at decoration time (with no
    arguments) to produce the template string, then replaced by the resulting
    :class:`PromptTemplate` in the module namespace.

    Args:
        name: Logical name (e.g. ``"react.system"``).
        version: Version string (default: ``"1.0"``).
        description: Human-readable purpose.
        tags: Optional labels.
        activate: If ``True`` (default), make this version active.

    Returns:
        A :class:`PromptTemplate` instance (replaces the decorated function).

    Example::

        @prompt("react.system", version="1.0", tags=["react"])
        def _():
            return \"\"\"
            You are a ReAct agent.
            Available tools: {tool_names}
            \"\"\"
    """

    def decorator(fn: Callable[..., str]) -> PromptTemplate:
        template_text = fn()
        return registry.register(
            name=name,
            version=version,
            template=template_text,
            description=description or (fn.__doc__ or ""),
            tags=list(tags or []),
            activate=activate,
        )

    return decorator


def render(prompt_name: str, version: str | None = None, **kwargs: Any) -> str:
    """Module-level shortcut for :meth:`PromptRegistry.render`.

    Args:
        prompt_name: Logical name.
        version: Specific version; if ``None`` uses the active version.
        **kwargs: Placeholder values (may include ``name``).

    Returns:
        Rendered prompt string.
    """
    return registry.render(prompt_name, version, **kwargs)


# ---------------------------------------------------------------------------
# Built-in prompts — register canonical versions for all patterns
# ---------------------------------------------------------------------------

registry.register(
    "react.system",
    "1.0",
    """\
You are a ReAct agent. Solve the task by alternating Thought/Action/Action Input/Observation steps.

Available tools: {tool_names}

Rules:
- Always start with "Thought:" to reason about the next step.
- Then write "Action:" with the exact tool name.
- Then write "Action Input:" with the tool argument.
- After receiving an Observation, continue reasoning.
- When you have a final answer, write "Final Answer:" on its own line.
""",
    description="System prompt for ReActAgent — ReAct loop with tool use",
    tags=["react", "system"],
)

registry.register(
    "react.user",
    "1.0",
    "Task: {task}",
    description="User turn for ReActAgent",
    tags=["react", "user"],
)

registry.register(
    "plan_execute.plan",
    "1.0",
    """\
You are a planning agent. Break the following task into at most {max_steps} concrete steps.
Return ONLY a numbered list, one step per line. No preamble.

Task: {task}
""",
    description="Planning prompt for PlanAndExecuteAgent",
    tags=["plan_execute", "planning"],
)

registry.register(
    "plan_execute.execute",
    "1.0",
    """\
You are executing step {step_num} of {total_steps} for the overall task:
{task}

This step: {step}

Previous results:
{previous_results}

Provide a concise result for this step only.
""",
    description="Execution prompt for each step in PlanAndExecuteAgent",
    tags=["plan_execute", "execution"],
)

registry.register(
    "reflexion.generate",
    "1.0",
    """\
Answer the following question clearly and concisely.

Question: {task}
""",
    description="Initial generation prompt for ReflexionAgent",
    tags=["reflexion", "generate"],
)

registry.register(
    "reflexion.critique",
    "1.0",
    """\
Critique the following answer. Identify any errors, gaps, or improvements.

Question: {task}
Answer: {answer}

Your critique:
""",
    description="Self-critique prompt for ReflexionAgent",
    tags=["reflexion", "critique"],
)

registry.register(
    "reflexion.refine",
    "1.0",
    """\
Improve the answer based on the critique below.

Question: {task}
Original answer: {answer}
Critique: {critique}

Improved answer:
""",
    description="Refinement prompt for ReflexionAgent",
    tags=["reflexion", "refine"],
)

registry.register(
    "rag.generate",
    "1.0",
    """\
Answer the question using ONLY the provided context. Cite sources when possible.
If the context does not contain enough information, say so.

Context:
{context}

Question: {task}
""",
    description="RAG generation prompt — grounded answer from retrieved context",
    tags=["rag", "generate"],
)

registry.register(
    "multi_agent.synthesize",
    "1.0",
    """\
You are synthesizing results from {n_agents} parallel agents into one coherent answer.

Task: {task}

Sub-results:
{sub_results}

Provide a unified, coherent answer that incorporates all relevant information.
""",
    description="Synthesis prompt for MultiAgentOrchestrator",
    tags=["multi_agent", "synthesize"],
)

registry.register(
    "hitl.resume",
    "1.0",
    """\
A tool call was blocked by the reviewer. Continue working on the task without that tool.

Task: {task}
Blocked tool: {tool_name}
Reason: {reason}
""",
    description="Prompt injected when a HITL tool call is rejected",
    tags=["hitl", "resume"],
)
