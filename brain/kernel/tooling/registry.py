"""ToolRegistry — central catalog of ToolSpec entries.

Agents and adapters register their tools here.  The ToolExecutor looks
specs up in the registry before each call.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolSpec

logger = logging.getLogger(__name__)

# Type alias for availability check functions
CheckFn = Callable[[], bool]


class ToolRegistry:
    """Central registry of ToolSpec entries.

    Thread-safe for reads; writes (register/unregister) should happen at
    startup before concurrent calls begin.

    Each tool may have an optional *check_fn* that gates availability at
    runtime (e.g. "is the API key set?", "is the database reachable?").
    """

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._callables: dict[str, Callable[..., Any]] = {}
        self._check_fns: dict[str, CheckFn] = {}
        self._registered_contract_fingerprints: dict[str, str] = {}

    # -----------------------------------------------------------------------
    # Registration
    # -----------------------------------------------------------------------

    def register(
        self,
        spec: ToolSpec,
        fn: Callable[..., Any] | None = None,
        *,
        check_fn: CheckFn | None = None,
    ) -> None:
        """Register a ToolSpec, optionally with its callable and availability check.

        Args:
            spec: The tool specification.
            fn: Callable implementation invoked by ToolExecutor.execute().
            check_fn: Optional callable returning True if the tool is currently
                       available (e.g. required env vars are set, service is up).
                       If None and ``spec.requires_env`` is non-empty, an auto
                       check_fn is generated from those env var names.
        """
        self._specs[spec.tool_id] = spec
        self._registered_contract_fingerprints[spec.tool_id] = spec.contract_fingerprint()
        if fn is not None:
            self._callables[spec.tool_id] = fn

        # Auto-generate check_fn from requires_env if none provided
        if check_fn is not None:
            self._check_fns[spec.tool_id] = check_fn
        elif spec.requires_env:
            env_vars = list(spec.requires_env)
            self._check_fns[spec.tool_id] = lambda _vars=env_vars: all(
                os.environ.get(v) for v in _vars
            )

        logger.debug(
            "ToolRegistry: registered %s (safety=%s, check=%s)",
            spec.tool_id,
            spec.safety_class.value,
            spec.tool_id in self._check_fns,
        )

    def register_fn(
        self,
        *,
        tool_id: str,
        name: str,
        fn: Callable[..., Any],
        safety_class: SafetyClass = SafetyClass.READ_ONLY,
        description: str = "",
        idempotent: bool = True,
        check_fn: CheckFn | None = None,
        requires_env: list[str] | None = None,
    ) -> ToolSpec:
        """Convenience: create a ToolSpec from kwargs and register it."""
        spec = ToolSpec(
            tool_id=tool_id,
            name=name,
            description=description,
            safety_class=safety_class,
            idempotent=idempotent,
            requires_env=requires_env or [],
        )
        self.register(spec, fn, check_fn=check_fn)
        return spec

    def unregister(self, tool_id: str) -> bool:
        removed = self._specs.pop(tool_id, None) is not None
        self._callables.pop(tool_id, None)
        self._check_fns.pop(tool_id, None)
        self._registered_contract_fingerprints.pop(tool_id, None)
        return removed

    # -----------------------------------------------------------------------
    # Availability
    # -----------------------------------------------------------------------

    def is_available(self, tool_id: str) -> bool:
        """Return True if the tool is registered and its check_fn passes.

        Tools without a check_fn are always considered available.
        """
        if tool_id not in self._specs:
            return False
        check = self._check_fns.get(tool_id)
        if check is None:
            return True
        try:
            return check()
        except Exception:  # noqa: BLE001
            logger.debug("ToolRegistry: check_fn for %s raised — treating as unavailable", tool_id)
            return False

    # -----------------------------------------------------------------------
    # Lookup
    # -----------------------------------------------------------------------

    def get(self, tool_id: str) -> ToolSpec | None:
        return self._specs.get(tool_id)

    def get_callable(self, tool_id: str) -> Callable[..., Any] | None:
        return self._callables.get(tool_id)

    def registered_contract_fingerprint(self, tool_id: str) -> str:
        """Return the fingerprint captured when the tool was registered."""

        return self._registered_contract_fingerprints.get(tool_id, "")

    def contract_status(self, tool_id: str) -> dict[str, Any]:
        """Return current-vs-registered contract fingerprint status."""

        spec = self.get(tool_id)
        if spec is None:
            return {
                "tool_id": tool_id,
                "status": "missing",
                "current_fingerprint": "",
                "registered_fingerprint": "",
                "mismatch": False,
            }
        current = spec.contract_fingerprint()
        registered = self.registered_contract_fingerprint(tool_id)
        mismatch = bool(registered and current != registered)
        return {
            "tool_id": tool_id,
            "status": "mismatch" if mismatch else "matched",
            "current_fingerprint": current,
            "registered_fingerprint": registered or current,
            "mismatch": mismatch,
        }

    def list_all(self, *, available_only: bool = False) -> list[ToolSpec]:
        """Return all registered tools, optionally filtered to available ones."""
        specs = sorted(self._specs.values(), key=lambda s: s.tool_id)
        if available_only:
            return [s for s in specs if self.is_available(s.tool_id)]
        return specs

    def list_ids(self, *, available_only: bool = False) -> list[str]:
        ids = sorted(self._specs.keys())
        if available_only:
            return [tid for tid in ids if self.is_available(tid)]
        return ids

    def filter_by_safety(
        self, max_class: SafetyClass, *, available_only: bool = False
    ) -> list[ToolSpec]:
        """Return tools at or below *max_class* in the safety hierarchy."""
        order = [
            SafetyClass.READ_ONLY,
            SafetyClass.LOCAL_WRITE,
            SafetyClass.NETWORK,
            SafetyClass.DESTRUCTIVE,
        ]
        cutoff = order.index(max_class)
        specs = [spec for spec in self._specs.values() if order.index(spec.safety_class) <= cutoff]
        if available_only:
            return [s for s in specs if self.is_available(s.tool_id)]
        return specs

    def filter_for_agent(self, agent_name: str, *, available_only: bool = False) -> list[ToolSpec]:
        """Return tools accessible to *agent_name* based on their allowlist."""
        specs = [spec for spec in self._specs.values() if spec.is_allowed_for_agent(agent_name)]
        if available_only:
            return [s for s in specs if self.is_available(s.tool_id)]
        return specs

    def __len__(self) -> int:
        return len(self._specs)

    def __contains__(self, tool_id: str) -> bool:
        return tool_id in self._specs


# ---------------------------------------------------------------------------
# Global default registry (singleton pattern)
# ---------------------------------------------------------------------------

_DEFAULT_REGISTRY: ToolRegistry | None = None

# Bootstrap hooks: callables that higher layers register at import time so the
# kernel can populate the default registry without itself importing upward.
# Each hook receives the registry and is invoked exactly once, after the
# kernel-owned built-ins have been registered.
_BOOTSTRAP_HOOKS: list[Callable[[ToolRegistry], None]] = []


def register_bootstrap_hook(hook: Callable[[ToolRegistry], None]) -> None:
    """Register *hook* to populate the default registry on first build.

    Hooks are invoked in registration order from inside
    :func:`get_default_registry` after the kernel built-ins are loaded.
    Safe to call before or after the registry has been built — late
    registrations simply run the hook against the existing registry.
    """
    if hook in _BOOTSTRAP_HOOKS:
        return
    _BOOTSTRAP_HOOKS.append(hook)
    if _DEFAULT_REGISTRY is not None:
        try:
            hook(_DEFAULT_REGISTRY)
        except Exception as exc:  # pragma: no cover - hook safety
            logger.warning("Bootstrap hook %s failed: %s", getattr(hook, "__name__", hook), exc)


def _register_builtins(registry: ToolRegistry) -> None:
    """Register kernel built-in tools into *registry*."""
    from brain.config import get_settings
    from brain.context_packs.service import ContextPackService
    from brain.contracts import FunctionToolSpec
    from brain.kernel.tools.local_platform import LocalPlatformToolService
    from brain.kernel.tools.platform_catalog import PLATFORM_TOOL_DEFINITIONS
    from brain.kernel.tools.vision import vision_analyze
    from brain.runtime.service_factory import (
        get_event_log,
        get_memory_retriever,
        get_memory_store,
        get_retriever,
    )

    registry.register(
        ToolSpec(
            tool_id="vision.analyze",
            name="Vision Analyzer",
            description="Analyze an image file and answer a question about it.",
            safety_class=SafetyClass.READ_ONLY,
            idempotent=True,
            args_schema=[
                ToolArgSchema(
                    name="image_path",
                    type="string",
                    required=True,
                    description="Path to the image file to analyze.",
                ),
                ToolArgSchema(
                    name="question",
                    type="string",
                    required=False,
                    description="Question to ask about the image.",
                    default="Describe this image.",
                ),
            ],
            requires_permission=[],
            allowlisted_agents=["*"],
        ),
        fn=vision_analyze,
    )

    settings = get_settings()
    event_log = get_event_log()
    context_pack_service = ContextPackService(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
        vault_path=settings.paths.vault,
        retriever=get_retriever(),
        event_log=event_log,
    )
    platform_tools = LocalPlatformToolService(
        settings=settings,
        event_log=event_log,
        memory_store=get_memory_store(),
        memory_retriever=get_memory_retriever(),
        context_pack_service=context_pack_service,
    )

    def _bind_dict_tool(fn: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[..., Any]:
        return lambda **kwargs: fn(kwargs)

    def _bind_service_tool(
        fn: Callable[[LocalPlatformToolService, dict[str, Any]], dict[str, Any]],
    ) -> Callable[..., Any]:
        return lambda **kwargs: fn(platform_tools, kwargs)

    for definition in PLATFORM_TOOL_DEFINITIONS:
        function_spec = definition.to_function_spec(platform_tools)
        if function_spec.fn is None:
            continue
        registry.register(
            function_spec.to_kernel_spec(
                tool_id=definition.kernel_tool_id,
                name=definition.display_name,
            ),
            fn=_bind_dict_tool(function_spec.fn),
        )
        for alias in definition.aliases:
            alias_function_spec = FunctionToolSpec(
                name=alias.name,
                description=function_spec.description,
                parameters=alias.parameters or function_spec.parameters,
                safety_class=function_spec.safety_class,
                idempotent=function_spec.idempotent,
                kernel_tool_id=alias.tool_id,
            )
            registry.register(
                alias_function_spec.to_kernel_spec(
                    tool_id=alias.tool_id,
                    name=alias.name,
                ),
                fn=_bind_service_tool(alias.bind),
            )

    from brain.ontology.tools import register_ontology_tools

    try:
        register_ontology_tools(registry)
    except Exception as exc:
        logger.warning("Failed to register ontology tools: %s", exc)


def get_default_registry() -> ToolRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = ToolRegistry()
        _register_builtins(_DEFAULT_REGISTRY)
        for hook in _BOOTSTRAP_HOOKS:
            try:
                hook(_DEFAULT_REGISTRY)
            except Exception as exc:  # pragma: no cover - hook safety
                logger.warning("Bootstrap hook %s failed: %s", getattr(hook, "__name__", hook), exc)
    _refresh_optional_integrations(_DEFAULT_REGISTRY)
    return _DEFAULT_REGISTRY


def _refresh_optional_integrations(registry: ToolRegistry) -> None:
    try:
        from brain.config import get_settings
        from brain.integrations.dify.registry_bridge import (
            DifyRegistryBridge,
            _is_dify_enabled,
            starter_app_specs,
        )
        from brain.integrations.n8n.registry_bridge import (
            N8nRegistryBridge,
            _is_n8n_enabled,
            starter_workflow_specs,
        )
        from brain.integrations.teams.registry_bridge import (
            TeamsRegistryBridge,
            teams_tool_ids,
        )
        from brain.state.event_log import EventLog
    except Exception as exc:  # pragma: no cover - startup safety
        logger.debug("Optional integration bootstrap skipped: %s", exc)
        return

    starter_ids = (
        [spec.tool_id for spec in starter_workflow_specs()]
        + [spec.tool_id for spec in starter_app_specs()]
        + teams_tool_ids()
    )
    for tool_id in starter_ids:
        registry.unregister(tool_id)

    try:
        settings = get_settings()
        event_log = EventLog(settings.paths.db_path)
    except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
        settings = get_settings()
        event_log = None

    try:
        TeamsRegistryBridge(registry, settings=settings, event_log=event_log).register_all()
    except Exception as exc:  # pragma: no cover - startup safety
        logger.warning("Failed to register Teams starter tools: %s", exc)

    try:
        if _is_n8n_enabled():
            N8nRegistryBridge(registry, event_log=event_log).register_all()
    except Exception as exc:  # pragma: no cover - startup safety
        logger.warning("Failed to register n8n starter tools: %s", exc)

    try:
        if _is_dify_enabled():
            DifyRegistryBridge(registry, event_log=event_log).register_all()
    except Exception as exc:  # pragma: no cover - startup safety
        logger.warning("Failed to register Dify starter tools: %s", exc)
