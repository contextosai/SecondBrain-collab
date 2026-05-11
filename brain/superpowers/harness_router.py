"""Harness Router — unified entry point for multi-harness task dispatch.

Key design elements:
  - Rich ``HarnessSpec`` descriptor per harness (binary, install pkg, env vars,
    capability flags, model-arg builder).
  - Central registry (``REGISTRY``) with ``get()``, ``ids()``, ``labels()`` helpers.
  - Concurrent version detection via ``ThreadPoolExecutor``.
  - ``LaunchSpec`` cleanly separates what-to-run from how-to-run it.

SecondBrain-specific features:
  - **Task classification** (keyword-based routing): auto-selects harness by
    whether the task looks like analysis/explain vs write/implement/fix.
  - **Vault context injection**: every harness run gets a ``<context>`` preamble
    built from SecondBrain's retrieval layer.
  - Three harnesses registered: ``claude``, ``codex``, ``gemini``.

Usage::

    router = HarnessRouter()
    result, routing = router.run("explain the data agent", context_preamble=ctx)
    print(f"used {routing.harness}: {routing.reason}")
    print(result.stdout)
"""

from __future__ import annotations

import re
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Literal, Optional

# ---------------------------------------------------------------------------
# Harness kind
# ---------------------------------------------------------------------------

HarnessKind = Literal["claude", "codex", "gemini"]

# ---------------------------------------------------------------------------
# HarnessSpec — rich descriptor for a coding-assistant CLI harness
# ---------------------------------------------------------------------------


@dataclass
class HarnessSpec:
    """Full specification for a coding-assistant CLI harness."""

    id: HarnessKind
    label: str
    binary: str
    install_pkg: str

    # API / auth env vars (used to selectively strip keys from bridge env)
    base_url_env: str = ""
    api_key_env: str = ""
    auth_token_env: str = ""
    model_env: str = ""

    # Capability flags
    supports_context_injection: bool = True  # can receive <context> preamble
    supports_worktree: bool = False  # supports --worktree / git worktrees
    supports_add_dirs: bool = True  # exposes extra directories to the harness
    supports_resume: bool = False  # can resume a prior provider session id
    supports_skills: bool = False  # reads provider-native .<tool>/skills/ dirs
    supports_mcp: bool = False  # can host MCP servers
    supports_sandbox: bool = False  # has an execution sandbox policy

    # True when SecondBrain has a first-class bridge implementation for this
    # harness (ClaudeBridge, CodexBridge, GeminiBridge). False means the CLI
    # is detected & visible in ``sb harness list`` but cannot yet be dispatched.
    bridge_implemented: bool = True

    # Model argument builder: given a model string, returns CLI args (or [])
    run_args_for_model: Optional[Callable[[str], list[str]]] = None

    # Human-readable install instruction
    install_hint: str = ""

    # Preferred task types for auto-routing (used in display / docs)
    best_for: str = ""


# ---------------------------------------------------------------------------
# Registry — all known harnesses (sorted for stable output)
# ---------------------------------------------------------------------------

REGISTRY: dict[str, HarnessSpec] = {
    "claude": HarnessSpec(
        id="claude",
        label="Claude Code",
        binary="claude",
        install_pkg="@anthropic-ai/claude-code",
        base_url_env="ANTHROPIC_BASE_URL",
        api_key_env="ANTHROPIC_API_KEY",
        auth_token_env="ANTHROPIC_AUTH_TOKEN",
        supports_worktree=True,
        supports_resume=True,
        supports_skills=True,
        supports_mcp=True,
        supports_sandbox=True,
        run_args_for_model=lambda m: ["--model", m] if m.strip() else [],
        install_hint="npm install -g @anthropic-ai/claude-code",
        best_for="Explain / Review / Summarize / Analyze",
    ),
    "codex": HarnessSpec(
        id="codex",
        label="Codex CLI",
        binary="codex",
        install_pkg="@openai/codex",
        base_url_env="OPENAI_BASE_URL",
        api_key_env="OPENAI_API_KEY",
        model_env="OPENAI_MODEL",
        supports_resume=True,
        supports_skills=True,
        supports_mcp=False,
        supports_sandbox=True,
        run_args_for_model=lambda m: ["--model", m] if m.strip() else [],
        install_hint="npm install -g @openai/codex",
        best_for="Write / Implement / Fix / Test",
    ),
    "gemini": HarnessSpec(
        id="gemini",
        label="Gemini CLI",
        binary="gemini",
        install_pkg="@google/gemini-cli",
        base_url_env="GOOGLE_GEMINI_BASE_URL",
        api_key_env="GEMINI_API_KEY",
        model_env="GEMINI_MODEL",
        supports_resume=False,
        supports_skills=False,
        run_args_for_model=lambda m: ["--model", m] if m.strip() else [],
        install_hint="npm install -g @google/gemini-cli",
        best_for="Explain / Cross-provider comparison / Creative",
    ),
}


# ---------------------------------------------------------------------------
# Probe-only registry — CLIs we detect but have no first-class bridge for yet.
# Keeping them in a separate dict preserves the ``HarnessKind`` Literal type
# for implemented bridges; probe-only entries are reported by
# :func:`probe_extended` for operator visibility but are not routed to.
# ---------------------------------------------------------------------------

PROBE_ONLY_REGISTRY: dict[str, HarnessSpec] = {
    "cursor-agent": HarnessSpec(
        id="cursor-agent",  # type: ignore[arg-type]
        label="Cursor Agent",
        binary="cursor-agent",
        install_pkg="cursor-agent (via Cursor installer)",
        supports_skills=True,
        bridge_implemented=False,
        install_hint="Install from https://cursor.sh/ and enable the agent CLI",
        best_for="IDE-integrated coding",
    ),
    "opencode": HarnessSpec(
        id="opencode",  # type: ignore[arg-type]
        label="OpenCode",
        binary="opencode",
        install_pkg="opencode",
        supports_skills=True,
        bridge_implemented=False,
        install_hint="See https://github.com/openclaw-ai/opencode",
        best_for="Open-source local agent",
    ),
    "pi": HarnessSpec(
        id="pi",  # type: ignore[arg-type]
        label="Pi Agent",
        binary="pi",
        install_pkg="pi-agent",
        supports_skills=True,
        bridge_implemented=False,
        install_hint="See Pi installation docs",
        best_for="Personal assistant",
    ),
    "openclaw": HarnessSpec(
        id="openclaw",  # type: ignore[arg-type]
        label="OpenClaw",
        binary="openclaw",
        install_pkg="openclaw",
        supports_skills=True,
        bridge_implemented=False,
        install_hint="See https://clawhub.ai/",
        best_for="Skill-marketplace agent",
    ),
}


def all_known_specs() -> dict[str, HarnessSpec]:
    """Return merged view of implemented + probe-only registry entries."""
    merged: dict[str, HarnessSpec] = {}
    merged.update(REGISTRY)
    merged.update(PROBE_ONLY_REGISTRY)
    return merged


def get(id: str) -> Optional[HarnessSpec]:
    """Return the HarnessSpec for *id*, or None if unknown."""
    return REGISTRY.get(id)


def ids() -> list[str]:
    """Return all registered harness IDs in sorted order."""
    return sorted(REGISTRY.keys())


def labels() -> list[str]:
    """Return display labels in the format ``'Label (id)'``."""
    return [f"{REGISTRY[i].label} ({i})" for i in ids()]


def parse_choice(raw: str) -> str:
    """Extract harness id from a label string like ``'Label (id)'``."""
    raw = raw.strip()
    if raw.endswith(")") and "(" in raw:
        return raw[raw.rfind("(") + 1 : -1]
    return raw


# ---------------------------------------------------------------------------
# Version detection — concurrent
# ---------------------------------------------------------------------------


@dataclass
class HarnessInfo:
    """Runtime status of a registered harness."""

    spec: HarnessSpec
    installed: bool
    version: str  # empty string if not installed or version unknown

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def available(self) -> bool:
        return self.installed

    def capabilities(self) -> dict[str, bool]:
        """Return a dict of capability flag name → bool for display/JSON."""
        return {
            "resume": self.spec.supports_resume,
            "skills": self.spec.supports_skills,
            "mcp": self.spec.supports_mcp,
            "sandbox": self.spec.supports_sandbox,
            "worktree": self.spec.supports_worktree,
            "context": self.spec.supports_context_injection,
            "bridge_implemented": self.spec.bridge_implemented,
        }

    def to_dict(self) -> dict[str, object]:
        """JSON-friendly snapshot for CLI ``--json`` output."""
        import shutil as _shutil

        return {
            "id": self.id,
            "label": self.spec.label,
            "binary": self.spec.binary,
            "binary_path": _shutil.which(self.spec.binary) or "",
            "installed": self.installed,
            "available": self.available,
            "version": self.version,
            "install_pkg": self.spec.install_pkg,
            "install_hint": self.spec.install_hint,
            "best_for": self.spec.best_for,
            "capabilities": self.capabilities(),
        }


def _detect_version(spec: HarnessSpec) -> str:
    """Run the harness binary with --version and return the first output line."""
    import subprocess

    if not shutil.which(spec.binary):
        return ""
    try:
        proc = subprocess.run(
            [spec.binary, "--version"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return out.splitlines()[0] if out else ""
    except Exception:
        return ""


def probe_extended(
    *,
    include_probe_only: bool = True,
    max_workers: int = 8,
) -> list[HarnessInfo]:
    """Probe implemented *and* probe-only CLIs in one pass.

    Used by ``sb harness list`` when the operator wants the full picture
    including third-party CLIs (cursor-agent, opencode, pi, openclaw) that
    have no first-class bridge yet but are still worth detecting.
    """
    specs: list[HarnessSpec] = list(REGISTRY.values())
    if include_probe_only:
        specs.extend(PROBE_ONLY_REGISTRY.values())

    def _probe(spec: HarnessSpec) -> HarnessInfo:
        installed = shutil.which(spec.binary) is not None
        version = _detect_version(spec) if installed else ""
        return HarnessInfo(spec=spec, installed=installed, version=version)

    results: list[HarnessInfo] = []
    with ThreadPoolExecutor(max_workers=min(max_workers, len(specs))) as pool:
        for info in pool.map(_probe, specs):
            results.append(info)
    # Preserve registration order: implemented first, then probe-only
    ordered_ids = list(REGISTRY.keys()) + (
        list(PROBE_ONLY_REGISTRY.keys()) if include_probe_only else []
    )
    by_id = {r.id: r for r in results}
    return [by_id[i] for i in ordered_ids if i in by_id]


def probe_harnesses(
    harness_ids: Optional[list[str]] = None,
    *,
    max_workers: int = 4,
) -> list[HarnessInfo]:
    """Return :class:`HarnessInfo` for each registered harness.

    Version detection runs concurrently across all harnesses to avoid serial
    subprocess waits.

    Args:
        harness_ids: Subset of IDs to probe (default: all registered).
        max_workers: Thread pool size for parallel probing.
    """
    target_ids = harness_ids if harness_ids is not None else ids()
    specs = [REGISTRY[i] for i in target_ids if i in REGISTRY]

    results: dict[str, HarnessInfo] = {}

    def _probe(spec: HarnessSpec) -> HarnessInfo:
        installed = shutil.which(spec.binary) is not None
        version = _detect_version(spec) if installed else ""
        return HarnessInfo(spec=spec, installed=installed, version=version)

    with ThreadPoolExecutor(max_workers=min(max_workers, len(specs))) as pool:
        futures = {pool.submit(_probe, spec): spec for spec in specs}
        for future in as_completed(futures):
            info = future.result()
            results[info.id] = info

    return [results[i] for i in target_ids if i in results]


# ---------------------------------------------------------------------------
# Task classification — keyword-based routing
# ---------------------------------------------------------------------------

_ANALYSIS_RE = re.compile(
    r"\b(explain|review|audit|analyse|analyze|summarize|summarise|describe|understand|assess|"
    r"what is|what are|how does|why does|tell me about|read|inspect|check|explore|investigate)\b",
    re.IGNORECASE,
)

_CODING_RE = re.compile(
    r"\b(write|implement|add|create|generate|build|make|"
    r"fix|repair|debug|refactor|rewrite|update|modify|change|"
    r"test|spec|coverage|lint|format)\b",
    re.IGNORECASE,
)

# Preferred order when routing analysis tasks (reasoning-first)
_ANALYSIS_PREFERENCE: list[HarnessKind] = ["claude", "gemini", "codex"]
# Preferred order when routing coding/execution tasks
_CODING_PREFERENCE: list[HarnessKind] = ["codex", "claude", "gemini"]


def classify_task(task: str) -> list[HarnessKind]:
    """Return harness preference list for *task*.

    Counts keyword hits for analysis vs coding signals and returns an ordered
    preference list — first entry is the primary recommendation, rest are fallbacks.
    """
    analysis_hits = len(_ANALYSIS_RE.findall(task))
    coding_hits = len(_CODING_RE.findall(task))
    if coding_hits > analysis_hits:
        return list(_CODING_PREFERENCE)
    return list(_ANALYSIS_PREFERENCE)


# ---------------------------------------------------------------------------
# LaunchSpec — what to run
# ---------------------------------------------------------------------------


@dataclass
class LaunchSpec:
    """Parameters needed to dispatch a task to a harness bridge."""

    harness: HarnessSpec
    task: str
    context_preamble: str = ""
    model: Optional[str] = None
    cwd: object = None  # str | Path | None
    add_dirs: list = field(default_factory=list)
    approval_mode: str = "suggest"  # codex only
    permission_mode: Optional[str] = None  # claude only
    timeout: int = 300


# ---------------------------------------------------------------------------
# RoutingResult — records which harness was selected and why
# ---------------------------------------------------------------------------


@dataclass
class RoutingResult:
    """Documents the routing decision for observability."""

    harness: HarnessKind
    reason: str
    fallback: bool = False  # True if the top-preference was unavailable


# ---------------------------------------------------------------------------
# HarnessRouter
# ---------------------------------------------------------------------------


class HarnessRouter:
    """Auto-selects and dispatches to the best available harness.

    Internal structure:
      - ``list_harnesses()`` — concurrent availability + version probing
      - ``select()``          — automated harness selection (keyword routing + fallback)
      - ``run()``/``review()`` — dispatch to the correct bridge subprocess

    SecondBrain adds task classification so the selection is automatic rather
    than requiring an interactive TUI session.

    Usage::

        router = HarnessRouter()
        result, routing = router.run(
            "explain the agentic runtime",
            context_preamble=vault_ctx,
        )
    """

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def list_harnesses(self) -> list[HarnessInfo]:
        """Return status for all registered harnesses (concurrent version probe)."""
        return probe_harnesses()

    def available_harnesses(self) -> list[HarnessKind]:
        """Return kinds for harnesses that are actually installed."""
        return [h.id for h in self.list_harnesses() if h.available]

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    def select(
        self,
        task: str,
        hint: Optional[HarnessKind] = None,
    ) -> tuple[HarnessKind, RoutingResult]:
        """Select the harness for *task*.

        Args:
            task: Natural-language task description.
            hint: Explicit override (``"claude"``, ``"codex"``, or ``"gemini"``).

        Returns:
            ``(selected_kind, RoutingResult)``

        Raises:
            RuntimeError: No harness is installed at all.
        """
        available = self.available_harnesses()
        if not available:
            raise RuntimeError(
                "No harness available. Install at least one:\n"
                + "\n".join(f"  {REGISTRY[i].install_hint}" for i in ids() if i in REGISTRY)
            )

        if hint is not None:
            if hint in available:
                return hint, RoutingResult(
                    harness=hint,
                    reason=f"explicit --harness {hint}",
                    fallback=False,
                )
            # Hint given but not available — fall through to auto-select with note
            preference = classify_task(task)
            for kind in preference:
                if kind in available:
                    return kind, RoutingResult(
                        harness=kind,
                        reason=(
                            f"--harness {hint} not installed; "
                            f"auto-selected {kind} (task: {'coding' if kind in _CODING_PREFERENCE[:1] else 'analysis'})"  # noqa: E501
                        ),
                        fallback=True,
                    )
            # Shouldn't reach here since available is non-empty
            return available[0], RoutingResult(
                harness=available[0],
                reason=f"--harness {hint} not installed; only {available[0]} available",
                fallback=True,
            )

        # Auto-select by task classification
        preference = classify_task(task)
        for kind in preference:
            if kind in available:
                is_top = kind == preference[0]
                return kind, RoutingResult(
                    harness=kind,
                    reason=f"task classification → {kind}",
                    fallback=not is_top,
                )

        # Shouldn't reach here
        return available[0], RoutingResult(
            harness=available[0],
            reason=f"fallback to only available harness: {available[0]}",
            fallback=True,
        )

    # ------------------------------------------------------------------
    # Dispatch helpers
    # ------------------------------------------------------------------

    def _get_bridge(self, kind: HarnessKind):
        """Return the appropriate bridge instance for *kind*."""
        if kind == "claude":
            from brain.superpowers.claude_bridge import ClaudeBridge

            return ClaudeBridge()
        if kind == "codex":
            from brain.superpowers.codex_bridge import CodexBridge

            return CodexBridge()
        if kind == "gemini":
            from brain.superpowers.gemini_bridge import GeminiBridge

            return GeminiBridge()
        raise ValueError(f"Unknown harness kind: {kind!r}")

    # ------------------------------------------------------------------
    # Public run / review API
    # ------------------------------------------------------------------

    def run(
        self,
        task: str,
        context_preamble: str = "",
        hint: Optional[HarnessKind] = None,
        model: Optional[str] = None,
        cwd=None,
        add_dirs=None,
        approval_mode: str = "suggest",
        permission_mode: Optional[str] = None,
        timeout: int = 300,
    ):
        """Run *task* on the best available harness.

        Returns:
            ``(BridgeResult, RoutingResult)``
        """
        kind, routing = self.select(task, hint=hint)
        bridge = self._get_bridge(kind)

        if kind == "claude":
            result = bridge.run(
                task,
                context_preamble=context_preamble,
                model=model,
                cwd=cwd,
                add_dirs=add_dirs,
                permission_mode=permission_mode,
                timeout=timeout,
            )
        elif kind == "codex":
            result = bridge.run(
                task,
                context_preamble=context_preamble,
                approval_mode=approval_mode,
                model=model,
                cwd=cwd,
                add_dirs=add_dirs,
                timeout=timeout,
            )
        else:  # gemini
            result = bridge.run(
                task,
                context_preamble=context_preamble,
                model=model,
                cwd=cwd,
                add_dirs=add_dirs,
                timeout=timeout,
            )

        return result, routing

    def review(
        self,
        path,
        context_preamble: str = "",
        hint: Optional[HarnessKind] = None,
        model: Optional[str] = None,
        cwd=None,
        add_dirs=None,
        approval_mode: str = "suggest",
        permission_mode: Optional[str] = None,
        timeout: int = 180,
    ):
        """Review a file/directory using the best available harness.

        Reviews default to Claude (reasoning-first) unless overridden.
        Returns ``(BridgeResult, RoutingResult)``.
        """
        # Reviews are analysis tasks — bias toward Claude/Gemini
        effective_hint = hint if hint is not None else "claude"
        kind, routing = self.select(f"review {path}", hint=effective_hint)
        bridge = self._get_bridge(kind)

        if kind == "claude":
            result = bridge.review(
                path,
                context_preamble=context_preamble,
                model=model,
                cwd=cwd,
                add_dirs=add_dirs,
                permission_mode=permission_mode,
                timeout=timeout,
            )
        elif kind == "codex":
            result = bridge.review(
                path,
                context_preamble=context_preamble,
                approval_mode=approval_mode,
                cwd=cwd,
                add_dirs=add_dirs,
                timeout=timeout,
            )
        else:  # gemini
            result = bridge.review(
                path,
                context_preamble=context_preamble,
                model=model,
                cwd=cwd,
                add_dirs=add_dirs,
                timeout=timeout,
            )

        return result, routing
